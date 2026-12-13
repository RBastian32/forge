"""The dispatcher against fake engines and the fake bd, in real git worktrees."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge import config as config_mod
from forge.api import Project
from forge.dispatcher import AlreadyRunning, Dispatcher, cost_note
from forge.env import secrets_in

from conftest import FakeEngines, git

HANDOFF = ["forge", "handoff", "--summary", "Adds the greeting."]
NO_FINDINGS = {"summary": "Does what the bead asks.", "acceptance": [], "findings": []}


def code(path: str = "hello.txt", text: str = "hello\n") -> list[dict]:
    return [
        {"say": "Writing the test first."},
        {"commit": {"path": path, "text": text, "message": "[bead] add greeting"}},
        {"run": HANDOFF},
        {"say": "Handed off."},
    ]


def finding(**kw) -> dict:
    base = {
        "file": "hello.txt",
        "line": 1,
        "severity": "P0",
        "title": "Greets the wrong planet",
        "problem": "Prints 'hello' but the bead asks for 'hello, world'.",
        "evidence": "cat hello.txt prints 'hello'",
        "spec": "Acceptance 1: prints hello, world",
        "kind": "new",
        "refers_to": "",
    }
    return {**base, **kw}


def review_with(*items: dict) -> list[dict]:
    return [{"result": {"structured": {**NO_FINDINGS, "findings": list(items)}}}]


def rule(*rulings: tuple[str, str], question: str = "") -> list[dict]:
    return [
        {
            "result": {
                "structured": {
                    "rulings": [
                        {"id": i, "ruling": r, "reason": f"because {r}"} for i, r in rulings
                    ],
                    "question": question,
                }
            }
        }
    ]


class Harness:
    def __init__(self, project: Project, engines: FakeEngines) -> None:
        self.project = project
        self.engines = engines
        self.lines: list[str] = []
        self.notes: list[tuple[str, bool]] = []

    def dispatcher(self, *, merge: bool = False, **kw) -> Dispatcher:
        """Merges are held unless a test asks for them, so that tests about
        coding and review can look at the bead before it is merged."""
        d = Dispatcher(
            self.project,
            log=self.lines.append,
            notify=lambda text, sound=False, bead="": self.notes.append((text, sound)),
            **kw,
        )
        d.hold_merges = not merge
        return d

    def run(self, *, merge: bool = False, **kw) -> Dispatcher:
        d = self.dispatcher(merge=merge)
        assert d.run(once=True, **kw) == 0
        return d

    def bead(self, title: str = "Add a greeting", **kw):
        kw.setdefault("assignee", "Ralph")
        kw.setdefault("labels", ["tier:standard"])
        kw.setdefault("acceptance", "1. prints hello, world")
        return self.project.tracker.create(title, **kw)

    def show(self, bead_id: str):
        return self.project.tracker.show(bead_id)

    def sessions(self) -> list[dict]:
        return list(self.project.store.sessions())

    def events(self, type: str) -> list[dict]:
        return [e for e in self.project.store.events() if e["type"] == type]

    def log(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture
def h(fast_project: Project, engines: FakeEngines) -> Harness:
    return Harness(fast_project, engines)


def harness_with(
    repo: Path, engines: FakeEngines, extra_toml: str, replace: tuple[str, str] | None = None
) -> Harness:
    """A harness on a project whose forge.toml has something added or changed."""
    from forge.testing import MemoryTracker

    text = (repo / "forge.toml").read_text()
    if replace:
        text = text.replace(*replace)
    (repo / "forge.toml").write_text(text + extra_toml)
    # committed, so that the primary checkout is clean and can be merged into
    git(repo, "commit", "-q", "--allow-empty", "-am", "test configuration")
    cfg = config_mod.load(repo / "forge.toml")
    path = cfg.primary / ".beads" / "fake.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return Harness(Project.for_config(cfg, tracker=MemoryTracker(path=path)), engines)


# ---- the happy path -------------------------------------------------------------------


def test_a_bead_goes_from_ready_to_merge_wait_in_two_sessions(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run()
    got = h.show(bead.id)
    assert (got.loop, got.round, got.assignee, got.status) == (
        "merge-wait",
        1,
        "Alice",
        "in_progress",
    )
    roles = [s["role"] for s in h.sessions()]
    assert roles == ["coder", "reviewer"]  # no judge: nothing was proposed as blocking
    assert "Claimed for Ralph" in got.notes
    assert "Handed off by Ralph for review round 1." in got.notes
    assert "Review round 1 started" in got.notes
    assert "Review round 1 passed. No findings." in got.notes
    assert got.notes.count("Session cost:") == 2


def test_the_coder_session_gets_a_brief_a_worktree_and_a_clean_environment(
    h: Harness, monkeypatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:secret")
    monkeypatch.setenv("GH_TOKEN", "ghp_secret")
    bead = h.bead(description="Print a greeting.")
    h.engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    call = h.engines.calls()[0]
    cfg = h.project.cfg
    assert call["cwd"] == str(cfg.coder_worktrees()[0].resolve())
    assert (
        git(Path(call["cwd"]), "rev-parse", "--abbrev-ref", "HEAD")
        == f"feat/add-a-greeting-{bead.id}"
    )
    env = call["env"]
    assert secrets_in(env) == []
    assert (env["FORGE_ROLE"], env["FORGE_BEAD"], env["BEADS_ACTOR"]) == ("coder", bead.id, "Ralph")
    assert env["PATH"].split(":")[0] == str(cfg.state_dir / "bin")
    prompt = call["argv"][call["argv"].index("-p") + 1]
    assert prompt.startswith("# Session brief")
    assert f"- Bead: `{bead.id}`: Add a greeting" in prompt
    assert "State: coding, review round 0, tier standard" in prompt
    assert f"Branch: `feat/add-a-greeting-{bead.id}`, based on `main`" in prompt
    assert "Gate: `test ! -f FAIL`" in prompt
    assert "This is new work." in prompt
    assert "Print a greeting." in prompt and "1. prints hello, world" in prompt
    assert "# Your role: coder" in prompt and "# Project facts" in prompt
    assert (
        prompt.index("# Session brief")
        < prompt.index("# Your role")
        < prompt.index("# Project facts")
    )
    argv = call["argv"]
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[argv.index("--max-turns") + 1] == "80"
    assert argv[argv.index("--max-budget-usd") + 1] == "6"


def test_each_real_session_has_one_cost_record_and_one_note(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": [*code(), {"result": {"cost": 0.43, "turns": 12}}]}
    )
    h.run(max_sessions=1)
    (row,) = h.sessions()
    assert row["bead"] == bead.id and row["role"] == "coder" and row["tier"] == "standard"
    assert row["cost_usd"] == 0.43 and row["cost_kind"] == "reported" and row["turns"] == 12
    assert row["engine"] == "claude" and row["label"] == "cc/claude-sonnet-5-5"
    assert row["outcome"] == "ok" and row["wall_seconds"] >= 0
    note = [n for n in h.show(bead.id).notes.splitlines() if n.startswith("Session cost:")]
    assert len(note) == 1
    assert note[0].startswith("Session cost: Ralph, cc/claude-sonnet-5-5, $0.43 est., 0m0")
    assert note[0].endswith("wall, 12 turns")
    ended = h.events("session_ended")
    assert len(ended) == 1 and ended[0]["cost_usd"] == 0.43
    assert [e["tool"] for e in h.events("tool_call")] == ["Write", "Bash"]
    assert Path(row["log"]).read_text().startswith('{"type": "forge.session"')


def test_cost_note_formats() -> None:
    row = {
        "agent": "Alice",
        "label": "codex/codex default",
        "cost_usd": None,
        "cost_kind": "unknown",
        "wall_seconds": 3725,
        "turns": 1,
    }
    assert (
        cost_note(row)
        == "Session cost: Alice, codex/codex default, cost unknown, 1h02m wall, 1 turns"
    )
    row = {
        "agent": "Ralph",
        "label": "cc@local/qwen",
        "cost_usd": 0.0,
        "cost_kind": "local",
        "wall_seconds": 61,
        "turns": 9,
    }
    assert (
        cost_note(row)
        == "Session cost: Ralph, cc@local/qwen, $0.00 (local model), 1m01s wall, 9 turns"
    )


# ---- rate limits ----------------------------------------------------------------------


def test_a_limit_reply_is_not_a_session(h: Harness) -> None:
    """The evidence case: 223 of 775 'sessions' were only the limit reply, and
    each wrote a $0 cost note. Now: no record, no note, one message, and the
    dispatcher waits instead of starting another session."""
    bead = h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"replay": "claude-rate-limit.jsonl"}]})
    d = h.dispatcher(clock=lambda: 1795836000.0)  # an hour before the reset in the fixture
    assert d.run(once=True) == 0
    assert len(h.engines.calls()) == 1  # not one every 30 seconds
    assert h.sessions() == []
    got = h.show(bead.id)
    assert "Session cost:" not in got.notes
    assert got.loop == "coding"  # still claimed, waiting
    (event,) = h.events("rate_limit")
    assert event["provider"] == "claude" and event["counted_as_session"] is False
    assert event["until"] == 1795839630.0
    assert len(h.notes) == 1 and "claude usage limit reached" in h.notes[0][0]
    assert "forge is waiting" in h.notes[0][0]
    assert "waiting  " in h.log() and "usage limit" in h.log()
    assert h.project.store.bead_state(bead.id).get("crashes", 0) == 0
    run = json.loads(h.project.store.run_path.read_text())
    assert "claude" in run["limits"]


def test_work_resumes_after_the_reset(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"replay": "claude-rate-limit.jsonl"}]},
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    now = {"t": 1795836000.0}
    h.dispatcher(clock=lambda: now["t"]).run(once=True)
    assert h.show(bead.id).loop == "coding"
    now["t"] = 1795839700.0  # past the reset
    h.dispatcher(clock=lambda: now["t"]).run(once=True)
    assert h.show(bead.id).loop == "merge-wait"
    assert len(h.notes) == 1  # one message for the whole limit


def test_a_configured_fallback_takes_over_at_a_limit(repo: Path, fake_bd: Path, engines) -> None:
    h = harness_with(
        repo,
        engines,
        '\n[rate_limits]\non_limit = "fallback"\n'
        '[[rate_limits.fallback.coder]]\nengine = "codex"\n',
    )
    bead = h.bead()
    engines.plan(
        {
            "match": {"role": "coder", "engine": "claude"},
            "steps": [{"replay": "claude-rate-limit.jsonl"}],
        },
        {"match": {"role": "coder", "engine": "codex"}, "steps": code()},
    )
    h.dispatcher(clock=lambda: 1795836000.0).run(once=True, max_sessions=2)
    used = [c["engine"] for c in engines.calls() if c["role"] == "coder"]
    assert used == ["claude", "codex"]
    assert h.show(bead.id).loop == "review"
    (row,) = h.sessions()
    assert row["engine"] == "codex" and row["route_source"] == "fallback"
    assert any("using codex/codex default for the coder" in text for text, _ in h.notes)
    assert "fallback routes" in h.notes[0][0]


def test_a_session_cut_short_by_a_limit_is_recorded_but_not_a_failure(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan(
        {
            "match": {"role": "coder"},
            "steps": [
                {"commit": {"path": "a.txt", "text": "a\n"}},
                {
                    "result": {
                        "is_error": True,
                        "api_error_status": 429,
                        "cost": 0.9,
                        "turns": 14,
                        "text": "You've hit your 5-hour limit · resets 10:20pm (America/Chicago)",
                    }
                },
            ],
        }
    )
    h.run()
    (row,) = h.sessions()
    assert row["outcome"] == "limit" and row["cost_usd"] == 0.9
    state = h.project.store.bead_state(bead.id)
    assert state.get("crashes", 0) == 0 and state.get("no_progress", 0) == 0
    assert "cut short by a usage limit" in state["session_note"]


# ---- sessions that do not finish ------------------------------------------------------


def test_two_sessions_without_a_handoff_promote_the_tier(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"say": "I looked around."}]})
    h.run(max_sessions=2)
    got = h.show(bead.id)
    assert got.tier == "hard" and got.loop == "coding"
    assert "Promoted from tier standard to hard: 2 sessions ended without a handoff" in got.notes
    assert len(h.sessions()) == 2
    # the second session was told what happened to the first
    second = h.engines.calls()[1]
    prompt = second["argv"][second["argv"].index("-p") + 1]
    assert "ended without running forge handoff" in prompt


def test_the_promoted_bead_runs_on_the_stronger_route(h: Harness) -> None:
    h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"say": "nothing"}]})
    h.run(max_sessions=3)
    models = [c["argv"][c["argv"].index("--model") + 1] for c in h.engines.calls()]
    assert models == ["claude-sonnet-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]


def test_three_crashes_in_a_row_park_the_bead_and_tell_the_human(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"say": "boom"}, {"exit": 2}]})
    h.run()
    got = h.show(bead.id)
    assert (got.loop, got.assignee) == ("parked", "sam")
    assert "3 sessions in a row failed (the previous session failed (exit 2))" in got.notes
    assert len(h.sessions()) == 3
    assert [s["outcome"] for s in h.sessions()] == ["crash"] * 3
    assert any("3 sessions in a row failed" in text and sound for text, sound in h.notes)
    assert len(h.engines.calls()) == 3  # and then it stops


def test_a_timed_out_session_is_stopped_and_reported(repo: Path, fake_bd: Path, engines) -> None:
    h = harness_with(repo, engines, "", ('kill_grace = "2s"', 'kill_grace = "1s"\ntimeout = "1s"'))
    bead = h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": [{"say": "thinking"}, {"sleep": 60}]})
    h.run(max_sessions=1)
    (row,) = h.sessions()
    assert row["outcome"] == "timeout" and row["exit_code"] == 124
    assert any(f"Ralph session timed out after 1s on {bead.id}" in text for text, _ in h.notes)
    assert h.project.store.bead_state(bead.id)["no_progress"] == 1


def test_parked_by_the_agent_ends_the_work_until_the_human_answers(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan(
        {
            "match": {"role": "coder", "n": 1},
            "steps": [
                {
                    "run": [
                        "forge",
                        "park",
                        "Which planet should it greet?",
                        "--option",
                        "Mars",
                        "--option",
                        "Venus",
                        "--pick",
                        "1",
                        "--because",
                        "the spec mentions Mars",
                    ]
                }
            ],
        },
        {"match": {"role": "coder"}, "steps": code()},
    )
    h.run()
    assert h.show(bead.id).loop == "parked" and len(h.sessions()) == 1
    from forge import actions

    assert actions.decide(h.project, bead.id, "Greet the world.", outcome="fix").ok
    h.run(max_sessions=1)
    second = h.engines.calls()[1]
    prompt = second["argv"][second["argv"].index("-p") + 1]
    assert "sam decided the open question" in prompt
    # the answer comes with the question it answered
    assert "> Asked: Which planet should it greet?" in prompt
    assert "> Answer: Greet the world." in prompt
    assert h.show(bead.id).loop == "review"


def test_the_old_way_of_answering_still_works(h: Harness) -> None:
    """A note plus `bd update --assignee=Ralph` on a parked bead resumes it."""
    from forge.beads import Update

    bead = h.bead()
    h.engines.plan(
        {
            "match": {"role": "coder", "n": 1},
            "steps": [{"run": ["forge", "park", "unclear", "--open"]}],
        },
        {"match": {"role": "coder"}, "steps": code()},
    )
    h.run()
    h.project.tracker.update(
        bead.id, Update(note="sam: use option B", assignee="Ralph", if_assignee="sam")
    )
    h.run(max_sessions=1)
    got = h.show(bead.id)
    assert got.loop == "review" and "Ralph continues. reassigned by the human" in got.notes
    prompt = h.engines.calls()[1]["argv"][1]
    assert "sam: use option B" in prompt


def test_a_claimed_broken_base_is_checked_by_code(h: Harness, repo: Path) -> None:
    from conftest import commit_file

    commit_file(repo, "FAIL", "broken\n", "break main")
    bead = h.bead()
    h.engines.plan(
        {
            "match": {"role": "coder", "bead": bead.id},
            "steps": [{"run": ["forge", "block", "FAIL exists on main"]}],
        }
    )
    h.run(max_sessions=1)
    got = h.show(bead.id)
    assert (got.loop, got.status) == ("blocked", "open")
    bug = h.project.tracker.list(labels=["broken-main"])[0]
    assert [d.id for d in got.open_blockers] == [bug.id]
    assert any("is blocked behind" in text and sound for text, sound in h.notes)


def test_a_wrong_claim_about_the_base_is_refused_and_explained(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": [{"run": ["forge", "block", "tests fail"]}]}
    )
    h.run(max_sessions=2)
    assert h.show(bead.id).loop == "coding"
    assert h.project.tracker.list(labels=["broken-main"]) == []
    prompt = h.engines.calls()[1]["argv"][1]
    assert "forge ran the gate on the base and it passes" in prompt


# ---- scheduling ------------------------------------------------------------------------


def test_two_coder_slots_run_two_beads_at_once_in_their_own_worktrees(h: Harness) -> None:
    first, second = h.bead("First thing"), h.bead("Second thing")
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"sleep": 0.8}, *code("x.txt")]})
    d = h.dispatcher()
    d.acquire_lock()
    assert d.tick() == 2
    run = json.loads(h.project.store.run_path.read_text())
    assert sorted(s["slot"] for s in run["sessions"]) == ["coder-1", "coder-2"]
    assert {s["bead"] for s in run["sessions"]} == {first.id, second.id}
    assert len({s["worktree"] for s in run["sessions"]}) == 2
    d.shutdown()


def test_priority_and_work_in_flight_decide_the_order(h: Harness) -> None:
    low = h.bead("Low priority", priority=3)
    high = h.bead("High priority", priority=0)
    h.engines.plan({"match": {"role": "coder"}, "steps": code("y.txt")})
    h.run(max_sessions=1)
    assert h.engines.calls()[0]["bead"] == high.id
    # the finished bead's review comes before the other bead's coding
    h.engines.plan(
        {"match": {"role": "reviewer"}, "steps": review_with()},
        {"match": {"role": "coder"}, "steps": code("z.txt")},
    )
    d = h.dispatcher()
    d.acquire_lock()
    d.tick()
    started = [e for e in h.events("session_started")]
    assert (started[1]["bead"], started[1]["role"]) == (high.id, "reviewer")
    assert {e["bead"] for e in started[1:]} == {high.id, low.id}
    d.shutdown()


def test_beads_for_nobody_or_with_open_blockers_are_left_alone(h: Harness) -> None:
    first = h.bead("First")
    h.bead("Not refined", assignee="")
    h.bead("For the human", assignee="sam")
    h.bead("Epic", issue_type="epic")
    blocked = h.bead("Needs first", blocked_by=[first.id])
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"say": "x"}]})
    h.run(max_sessions=1)
    assert [c["bead"] for c in h.engines.calls()] == [first.id]
    d = h.dispatcher()
    assert d.job_for(h.show(blocked.id), h.project.tracker.ready_ids()) is None


def test_bd_being_down_is_not_no_work(
    bd_project: Project, engines: FakeEngines, tmp_path: Path, monkeypatch
) -> None:
    h = Harness(bd_project, engines)
    h.bead()
    fail = tmp_path / "fail"
    fail.write_text("50")
    monkeypatch.setenv("FAKE_BD_FAIL", str(fail))
    d = h.dispatcher()
    assert d.tick() == 0
    assert "bd is unavailable" in h.log() and "not treating it as no work" in h.log()
    assert h.engines.calls() == []


def test_only_one_dispatcher_per_project(h: Harness) -> None:
    first = h.dispatcher()
    first.acquire_lock()
    with pytest.raises(AlreadyRunning, match="already running for demo"):
        h.dispatcher().acquire_lock()
    first.shutdown()
    h.dispatcher().acquire_lock()  # free again after shutdown


def test_uncommitted_work_is_saved_before_a_worktree_is_reused(h: Harness) -> None:
    first = h.bead("First thing", priority=1)
    h.engines.plan(
        {
            "match": {"role": "coder", "bead": first.id, "n": 1},
            "steps": [
                {"write": {"path": "half.txt", "text": "half done\n"}},
                {"run": ["forge", "park", "need input", "--open"]},
            ],
        },
        {"match": {"role": "coder"}, "steps": code("other.txt")},
    )
    h.run(max_sessions=1)
    second = h.bead("Second thing", priority=2)
    h.run(max_sessions=1)
    worktree = h.project.cfg.coder_worktrees()[0]
    assert git(worktree, "rev-parse", "--abbrev-ref", "HEAD") == f"feat/second-thing-{second.id}"
    log = git(h.project.cfg.primary, "log", "--format=%s", f"feat/first-thing-{first.id}")
    assert "wip: uncommitted work saved by forge" in log
    files = git(h.project.cfg.primary, "ls-tree", "--name-only", f"feat/first-thing-{first.id}")
    assert "half.txt" in files


def test_the_wake_file_and_bd_changes_end_the_wait(h: Harness) -> None:
    import threading
    import time

    d = h.dispatcher()
    d.tick()
    began = time.time()
    threading.Timer(0.3, h.project.store.wake).start()
    d.wait()
    assert time.time() - began < 5  # the slow poll is two minutes


# ---- review, judge, rounds --------------------------------------------------------------


def review_plan(h: Harness, *rules: dict) -> None:
    h.engines.plan({"match": {"role": "coder", "n": 1}, "steps": code()}, *rules)


def test_a_proposed_blocker_goes_to_the_judge_and_back_to_the_coder(h: Harness) -> None:
    bead = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {
            "match": {"role": "coder", "n": 2},
            "steps": [
                {"commit": {"path": "hello.txt", "text": "hello, world\n", "message": "fix"}},
                {"run": HANDOFF},
            ],
        },
        {"match": {"role": "reviewer", "n": 2}, "steps": review_with()},
    )
    h.run()
    got = h.show(bead.id)
    assert (got.loop, got.round) == ("merge-wait", 2)
    assert [s["role"] for s in h.sessions()] == ["coder", "reviewer", "judge", "coder", "reviewer"]
    assert (
        "Returned to Ralph after review round 1. 1 blocking findings: r1-1 [P0] hello.txt:1"
        in got.notes
    )
    # a failed round moves the bead up a tier, so the fix ran on the stronger model
    assert got.tier == "hard"
    fix_call = [c for c in h.engines.calls() if c["role"] == "coder"][1]
    assert fix_call["argv"][fix_call["argv"].index("--model") + 1] == "claude-opus-5-5"
    prompt = fix_call["argv"][1]
    assert "Review round 1 found problems that a judge confirmed" in prompt
    assert "**r1-1** [P0] `hello.txt:1`: Greets the wrong planet" in prompt
    assert "Ruling (blocks): because blocks" in prompt
    # the second reviewer was told what to check
    # (the bead is on the hard tier now, so this review ran on Codex: a plain
    # `codex exec`, whose review subcommand takes no prompt together with --base)
    second = [c for c in h.engines.calls() if c["role"] == "reviewer"][1]
    assert second["engine"] == "codex" and second["argv"][0] == "exec"
    assert "review" not in second["argv"][:3] and "--base" not in second["argv"]
    second_review = second["argv"][-1]
    assert "This is review round 2." in second_review and "**r1-1**" in second_review
    rulings = h.events("ruling")
    assert [(r["id"], r["ruling"]) for r in rulings] == [("r1-1", "blocks")]


def test_the_judge_can_overrule_the_reviewer_and_the_bead_passes(h: Harness) -> None:
    bead = h.bead()
    review_plan(
        h,
        {
            "match": {"role": "reviewer"},
            "steps": review_with(
                finding(), finding(title="24x12 canvas clips", line=0, file="x.py")
            ),
        },
        {
            "match": {"role": "judge"},
            "steps": rule(("r1-1", "not_blocking"), ("r1-2", "follow_up")),
        },
    )
    h.run()
    got = h.show(bead.id)
    assert (got.loop, got.round, got.tier) == ("merge-wait", 1, "standard")
    assert "The judge ruled no finding blocking" in got.notes
    assert [s["role"] for s in h.sessions()] == ["coder", "reviewer", "judge"]
    follow = h.project.tracker.list(labels=["forge:follow-up"])
    assert len(follow) == 1 and follow[0].title == "24x12 canvas clips" and follow[0].assignee == ""
    assert f"Follow-up from {bead.id}" in follow[0].description
    from forge import review

    listed = review.findings_list(h.project, bead.id)
    assert [f["id"] for f in listed.data["findings"]] == ["r1-1"]


def test_only_a_spec_question_reaches_the_human(h: Harness) -> None:
    bead = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer"}, "steps": review_with(finding())},
        {
            "match": {"role": "judge"},
            "steps": rule(("r1-1", "spec_question"), question="World or Mars? The spec says both."),
        },
    )
    h.run()
    got = h.show(bead.id)
    assert (got.loop, got.assignee) == ("escalated", "sam")
    assert "Escalated to sam after review round 1: World or Mars? The spec says both." in got.notes


def test_findings_that_cannot_block_skip_the_judge(h: Harness) -> None:
    bead = h.bead()
    review_plan(
        h,
        {
            "match": {"role": "reviewer"},
            "steps": review_with(
                finding(severity="P1", title="Edge case"),
                finding(severity="P2", title="Cannot happen"),
                finding(evidence="", title="No evidence"),
                finding(spec="", title="No spec line"),
            ),
        },
    )
    h.run()
    got = h.show(bead.id)
    assert got.loop == "merge-wait" and "4 non-blocking findings" in got.notes
    assert [s["role"] for s in h.sessions()] == ["coder", "reviewer"]
    found = {e["title"]: e for e in h.events("finding")}
    assert found["No evidence"]["severity"] == "P1" and found["No evidence"]["reported"] == "P0"
    assert "no evidence" in found["No evidence"]["demoted"]


def test_round_two_cannot_block_on_new_findings(h: Harness) -> None:
    """The evidence case: round 2 mostly raised new findings instead of checking
    the round-1 fixes. Code now turns those into non-blocking findings."""
    bead = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {
            "match": {"role": "coder", "n": 2},
            "steps": [
                {"commit": {"path": "hello.txt", "text": "hello, world\n", "message": "fix"}},
                {"run": HANDOFF},
            ],
        },
        {
            "match": {"role": "reviewer", "n": 2},
            "steps": review_with(finding(file="other.py", line=40, title="A brand new complaint")),
        },
    )
    h.run()
    got = h.show(bead.id)
    assert (got.loop, got.round) == ("merge-wait", 2)
    assert [s["role"] for s in h.sessions()].count("judge") == 1  # no second judge session
    new = [e for e in h.events("finding") if e["round"] == 2][0]
    assert new["proposed"] is False and "new in a later round" in new["demoted"]


def test_round_two_blocks_on_an_unfixed_finding_and_on_a_regression(h: Harness) -> None:
    bead = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {
            "match": {"role": "coder", "n": 2},
            "steps": [
                {"commit": {"path": "extra.txt", "text": "one\ntwo\n", "message": "fix?"}},
                {"run": HANDOFF},
            ],
        },
        {
            "match": {"role": "reviewer", "n": 2},
            "steps": review_with(
                finding(kind="unfixed", refers_to="r1-1", title="Still the wrong planet"),
                finding(file="extra.txt", line=2, title="The fix broke line two"),
            ),
        },
        {
            "match": {"role": "judge", "n": 2},
            "steps": rule(("r2-1", "blocks"), ("r2-2", "not_blocking")),
        },
    )
    h.run(max_sessions=6)
    round_two = {e["id"]: e for e in h.events("finding") if e["round"] == 2}
    assert round_two["r2-1"]["proposed"] is True and round_two["r2-2"]["proposed"] is True
    assert h.show(bead.id).loop == "returned"


def test_a_bead_that_keeps_failing_review_is_parked_at_max_rounds(
    repo: Path, fake_bd: Path, engines
) -> None:
    h = harness_with(repo, engines, "", replace=("[review]\n", "[review]\nmax_rounds = 1\n"))
    bead = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer"}, "steps": review_with(finding())},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "blocks"))},
    )
    h.run()
    got = h.show(bead.id)
    assert (got.loop, got.assignee) == ("parked", "sam")
    assert "still 1 blocking findings after 1 review rounds" in got.notes


def test_a_reviewer_without_structured_output_submits_a_file(h: Harness) -> None:
    bead = h.bead()
    payload = json.dumps({**NO_FINDINGS, "findings": [finding(severity="P2")]})
    review_plan(
        h,
        {
            "match": {"role": "reviewer"},
            "steps": [
                {"write": {"path": "findings.json", "text": payload}},
                {"run": ["forge", "findings", "submit", "findings.json"]},
                {"result": {"text": "Submitted."}},
            ],
        },
    )
    h.run()
    assert h.show(bead.id).loop == "merge-wait"
    (run,) = [r for r in h.engines.runs() if r["cmd"][1] == "findings"]
    assert run["code"] == 0 and "1 findings recorded" in run["out"]


def test_a_review_with_no_usable_output_is_retried_once_then_parked(h: Harness) -> None:
    bead = h.bead()
    review_plan(h, {"match": {"role": "reviewer"}, "steps": [{"say": "Looks fine to me!"}]})
    h.run()
    got = h.show(bead.id)
    assert (got.loop, got.assignee) == ("parked", "sam")
    assert "Review not run: no usable findings in its output" in got.notes
    assert [s["role"] for s in h.sessions()] == ["coder", "reviewer", "reviewer"]
    assert any("review not run" in text for text, _ in h.notes)


def test_a_dispute_lets_the_coder_hand_back_without_a_change_and_reaches_the_judge(
    h: Harness,
) -> None:
    bead = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {
            "match": {"role": "coder", "n": 2},
            "steps": [
                {"run": ["forge", "dispute", "r1-1", "The bead says 'hello'; see line 3."]},
                {"run": HANDOFF},
            ],
        },
        {
            "match": {"role": "reviewer", "n": 2},
            "steps": review_with(finding(kind="unfixed", refers_to="r1-1")),
        },
        {"match": {"role": "judge", "n": 2}, "steps": rule(("r2-1", "not_blocking"))},
    )
    h.run()
    assert h.show(bead.id).loop == "merge-wait"
    judge_two = [c for c in h.engines.calls() if c["role"] == "judge"][1]["argv"][1]
    assert "## The coder's disputes" in judge_two
    assert "r1-1: The bead says 'hello'; see line 3." in judge_two
    assert "## Precedents" in judge_two and "## The diff hunks the findings point at" in judge_two


def test_the_reviewer_and_judge_run_on_their_routes_with_schemas(h: Harness) -> None:
    h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer"}, "steps": review_with(finding())},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "not_blocking"))},
    )
    h.run()
    calls = {c["role"]: c for c in h.engines.calls()}
    reviewer, judge = calls["reviewer"]["argv"], calls["judge"]["argv"]
    assert reviewer[reviewer.index("--model") + 1] == "claude-sonnet-5-5"
    schema = json.loads(reviewer[reviewer.index("--json-schema") + 1])
    assert "findings" in schema["properties"]
    assert judge[judge.index("--model") + 1] == "claude-opus-5-5"
    assert judge[judge.index("--effort") + 1] == "medium"
    assert "rulings" in json.loads(judge[judge.index("--json-schema") + 1])["properties"]
    assert calls["reviewer"]["cwd"] == str(h.project.cfg.reviewer_worktree().resolve())
    assert git(Path(calls["reviewer"]["cwd"]), "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
    assert calls["judge"]["env"]["BEADS_ACTOR"] == "Judge"


# ---- tiers, routing, the local model ------------------------------------------------------


def local_router(h: Harness, up: bool):
    from forge.ratelimit import Limits
    from forge.routing import Router

    cfg = h.project.cfg
    return Router(
        cfg,
        Limits(cfg.state_dir / "limits.json"),
        health=lambda c: (up, "ok" if up else "http://127.0.0.1:11436 is not reachable"),
    )


def test_a_bead_without_a_tier_is_classified_before_any_coding(h: Harness) -> None:
    bead = h.bead(labels=[])
    h.engines.plan(
        {
            "match": {"role": "classifier"},
            "steps": [
                {"result": {"structured": {"tier": "hard", "reason": "touches two modules"}}}
            ],
        },
        {"match": {"role": "coder"}, "steps": code()},
    )
    h.run(max_sessions=2)
    got = h.show(bead.id)
    assert got.tier == "hard"
    assert "Tier hard suggested by the classifier: touches two modules" in got.notes
    first, second = h.engines.calls()[:2]
    assert first["role"] == "classifier" and second["role"] == "coder"
    argv = first["argv"]
    assert argv[argv.index("--model") + 1] == "claude-haiku-5-5"
    assert "# Your task: suggest a difficulty tier" in argv[1] and "# Project facts" not in argv[1]
    assert first["cwd"].endswith(".forge/state/scratch")
    # the coder then ran on the hard route
    assert second["argv"][second["argv"].index("--model") + 1] == "claude-opus-5-5"
    assert [s["role"] for s in h.sessions()] == ["classifier", "coder"]


def test_a_silent_classifier_costs_one_session_and_the_bead_gets_standard(h: Harness) -> None:
    bead = h.bead(labels=[])
    h.engines.plan(
        {"match": {"role": "classifier"}, "steps": [{"say": "hmm"}]},
        {"match": {"role": "coder"}, "steps": code()},
    )
    h.run(max_sessions=2)
    got = h.show(bead.id)
    assert got.tier == "standard" and "Tier standard by default" in got.notes
    assert [c["role"] for c in h.engines.calls()] == ["classifier", "coder"]


def test_a_trivial_bead_runs_on_the_local_model_when_the_pc_is_up(h: Harness) -> None:
    bead = h.bead(labels=["tier:trivial"])
    h.engines.plan({"match": {"role": "coder"}, "steps": code()})
    d = h.dispatcher(router=local_router(h, up=True))
    d.run(once=True, max_sessions=1)
    (call,) = h.engines.calls()
    env, argv = call["env"], call["argv"]
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:11436"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "ollama"
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "65536"
    assert argv[argv.index("--model") + 1] == "qwen3.8:27b"
    assert argv[argv.index("--permission-mode") + 1] == "bypassPermissions"
    (row,) = h.sessions()
    assert row["engine"] == "claude-local" and row["cost_kind"] == "local" and row["cost_usd"] == 0
    assert "$0.00 (local model)" in h.show(bead.id).notes
    assert h.notes == []


def test_the_pc_being_down_sends_trivial_work_to_the_cloud_and_says_so_once(h: Harness) -> None:
    h.bead("One", labels=["tier:trivial"])
    h.bead("Two", labels=["tier:trivial"])
    h.engines.plan({"match": {"role": "coder"}, "steps": code()})
    d = h.dispatcher(router=local_router(h, up=False))
    d.run(once=True, max_sessions=2)
    calls = h.engines.calls()
    assert len(calls) == 2
    for call in calls:
        assert "ANTHROPIC_BASE_URL" not in call["env"]
        assert call["argv"][call["argv"].index("--model") + 1] == "claude-sonnet-5-5"
    said = [text for text, _ in h.notes if "local model is unavailable" in text]
    assert len(said) == 1 and "using cc/claude-sonnet-5-5 instead" in said[0]
    assert all(s["route_source"] == "local-down" for s in h.sessions())


def test_a_local_model_gets_one_review_round_before_a_stronger_model_takes_over(h: Harness) -> None:
    bead = h.bead(labels=["tier:trivial"])
    h.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": code()},
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": [{"say": "on it"}]},
    )
    d = h.dispatcher(router=local_router(h, up=True))
    d.run(once=True, max_sessions=4)
    coders = [c for c in h.engines.calls() if c["role"] == "coder"]
    assert "ANTHROPIC_BASE_URL" in coders[0]["env"]
    assert "ANTHROPIC_BASE_URL" not in coders[1]["env"]  # promoted to standard
    assert h.show(bead.id).tier == "standard"
    reviewer = next(c for c in h.engines.calls() if c["role"] == "reviewer")
    assert reviewer["argv"][reviewer["argv"].index("--effort") + 1] == "low"  # the quick pass
    assert "Review mode: quick" in reviewer["argv"][1]


def test_a_nearly_full_window_moves_new_jobs_to_the_fallback_before_the_limit(
    repo: Path, engines
) -> None:
    h = harness_with(
        repo,
        engines,
        '\n[rate_limits]\non_limit = "fallback"\n'
        '[[rate_limits.fallback.coder]]\nengine = "codex"\n',
    )
    h.bead()
    cfg = h.project.cfg
    (cfg.primary.parent / "home" / ".cache" / "herdr-usage").mkdir(parents=True)
    (cfg.primary.parent / "home" / ".cache" / "herdr-usage" / "claude.json").write_text(
        json.dumps({"rate_limits": {"five_hour": {"used_percentage": 92}}})
    )
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    (call,) = engines.calls()
    assert call["engine"] == "codex"
    assert any("claude is nearly full (5-hour window at 92%)" in text for text, _ in h.notes)
    assert h.sessions()[0]["route_source"] == "auto-swap"


def test_a_session_reporting_high_usage_is_remembered_for_the_next_job(h: Harness) -> None:
    h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"replay": "claude-ok.jsonl"}]})
    h.run(max_sessions=1)
    usage = json.loads((h.project.cfg.state_dir / "usage.json").read_text())
    assert usage["claude"]["five_hour"] == 42.0 and usage["claude"]["weekly"] == 67.0


def test_the_fw_engine_is_checked_before_use_and_runs_through_its_launcher(
    repo: Path, engines, fake_bin: Path, tmp_path: Path
) -> None:
    from conftest import write_script

    h = harness_with(
        repo,
        engines,
        '\n[routing.standard.coder]\nengine = "fw"\nmodel = "deepseek-flash-latest[1m]"\n',
    )
    bead = h.bead()
    # no fw on PATH yet: the route cannot be used, and forge says so once
    h.run(max_sessions=1)
    assert engines.calls() == []
    assert any("cannot use cc@fw/deepseek-flash-latest[1m]" in text for text, _ in h.notes)
    seen = tmp_path / "fw-args"
    write_script(
        fake_bin / "fw",
        f"open({str(seen)!r}, 'a').write(' '.join(sys.argv[1:4]) + '\\n')\n"
        "if '--check' in sys.argv: sys.exit(0)\n"
        "import fakeengine\n"
        "sys.exit(fakeengine.main('claude', sys.argv[sys.argv.index('--') + 1:]))\n",
    )
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    lines = seen.read_text().splitlines()
    assert lines[0] == "--model deepseek-flash-latest[1m] --check"
    assert lines[1] == "--model deepseek-flash-latest[1m] --"
    (call,) = engines.calls()
    assert "--model" not in call["argv"] and "--max-budget-usd" not in call["argv"]
    assert call["argv"][0] == "-p"
    (row,) = h.sessions()
    assert row["engine"] == "fw" and row["label"] == "cc@fw/deepseek-flash-latest[1m]"
    assert row["cost_kind"] == "estimated" and 0 < row["cost_usd"] < 0.05
    assert h.show(bead.id).loop == "review", (engines.runs(), h.log())


def test_simplify_is_off_by_default_and_can_be_turned_on_per_tier(repo: Path, engines) -> None:
    h = harness_with(repo, engines, "\n[routing.standard]\nsimplify = true\n")
    h.bead("Standard one")
    h.bead("Hard one", labels=["tier:hard"])
    engines.plan({"match": {"role": "coder"}, "steps": [{"say": "x"}]})
    h.run(max_sessions=2)
    prompts = {c["bead"]: c["argv"][1] for c in engines.calls()}
    assert set(prompts) == {"tst-001", "tst-002"}, h.log()
    standard, hard = prompts["tst-001"], prompts["tst-002"]
    assert "run `/simplify` on your diff" in standard
    assert "/simplify" not in hard


# ---- the merge queue (local mode) ----------------------------------------------------------


def full_plan(h: Harness, *extra: dict) -> None:
    """Every bead: one coder session that commits a file named after the bead,
    and a reviewer with no findings."""
    h.engines.plan(
        *extra,
        {
            "match": {"role": "coder"},
            "steps": [{"run": ["sh", "-c", COMMIT_OWN_FILE]}, {"run": HANDOFF}],
        },
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )


COMMIT_OWN_FILE = (
    'echo "work for $FORGE_BEAD" > "$FORGE_BEAD.txt" && git add -A && '
    'git commit -q -m "[$FORGE_BEAD] work"'
)


def test_a_passed_bead_is_merged_into_main_closed_and_given_to_the_human(h: Harness) -> None:
    bead = h.bead()
    full_plan(h)
    h.run(merge=True)
    got = h.show(bead.id)
    assert (got.loop, got.status, got.assignee) == ("accept", "closed", "sam")
    primary = h.project.cfg.primary
    assert (primary / f"{bead.id}.txt").read_text() == f"work for {bead.id}\n"
    subject = git(primary, "log", "-1", "--format=%s")
    assert subject == f"Merge feat/add-a-greeting-{bead.id}: Add a greeting [{bead.id}]"
    assert len(git(primary, "log", "-1", "--format=%P").split()) == 2  # a real merge commit
    assert "Merged into main." in got.notes and "merged as" in got.notes
    (event,) = h.events("merge")
    assert event["bead"] == bead.id and event["base"] == "main"
    assert event["sha"] == git(primary, "rev-parse", "HEAD")
    # the branch is gone and the coder worktree is free for the next bead
    assert f"feat/add-a-greeting-{bead.id}" not in git(primary, "branch", "--list")
    assert [e["where"] for e in h.events("gate")] == ["handoff", "merge"]


def test_two_beads_from_parallel_slots_merge_one_after_the_other(h: Harness) -> None:
    first, second = h.bead("First thing"), h.bead("Second thing")
    full_plan(h)
    h.run(merge=True)
    assert h.show(first.id).loop == "accept" and h.show(second.id).loop == "accept"
    primary = h.project.cfg.primary
    assert (primary / f"{first.id}.txt").exists() and (primary / f"{second.id}.txt").exists()
    merges = git(primary, "log", "--merges", "--format=%s").splitlines()
    assert len(merges) == 2
    assert git(primary, "status", "--porcelain", "--untracked-files=no") == ""


def test_a_conflict_sends_the_bead_back_for_a_rebase_and_then_merges_without_a_new_review(
    h: Harness,
) -> None:
    first, second = h.bead("First thing", priority=1), h.bead("Second thing", priority=2)
    same_file = (
        'echo "line from $FORGE_BEAD" > shared.txt && git add -A && '
        'git commit -q -m "[$FORGE_BEAD] shared"'
    )
    rebase = (
        "git rebase main >/dev/null 2>&1 || "
        '{ echo "both lines" > shared.txt; git add -A; GIT_EDITOR=true git rebase --continue; }'
    )
    h.engines.plan(
        {
            "match": {"role": "coder", "n": 1},
            "steps": [{"run": ["sh", "-c", same_file]}, {"run": HANDOFF}],
        },
        {"match": {"role": "reviewer"}, "steps": review_with()},
        {
            "match": {"role": "coder", "n": 2},
            "steps": [{"run": ["sh", "-c", rebase]}, {"run": HANDOFF}],
        },
    )
    h.run(merge=True)
    both = [h.show(first.id), h.show(second.id)]
    assert [b.loop for b in both] == ["accept", "accept"], h.log()
    # Either may reach the queue first; the other one conflicts and comes back.
    (got,) = [b for b in both if "Rebase needed:" in b.notes]
    assert "conflicts with main in: shared.txt" in got.notes
    assert "The rebase did not change the diff" not in got.notes  # the diff did change
    assert "Review round 1 resumed. The rebase changed the diff." in got.notes
    assert (h.project.cfg.primary / "shared.txt").read_text() == "both lines\n"
    coder_calls = [c for c in h.engines.calls() if c["bead"] == got.id and c["role"] == "coder"]
    rebase_prompt = coder_calls[1]["argv"][1]
    assert "no longer merges cleanly into `main`" in rebase_prompt
    assert "The merge was not possible" in rebase_prompt
    assert got.round == 1  # a rebase is not a new review round


def run_until(h: Harness, bead_id: str, state: str, *, rounds: int = 400):
    """Tick a dispatcher until the bead reaches ``state`` with nothing merging."""
    import time

    d = h.dispatcher()
    d.acquire_lock()
    try:
        for _ in range(rounds):
            d.tick()
            if h.show(bead_id).loop == state and "merge" not in d.running:
                return
            time.sleep(0.05)
        raise AssertionError(f"{bead_id} never reached {state}: {h.log()}")
    finally:
        d.shutdown()


def test_a_clean_rebase_goes_straight_back_to_the_merge_queue(h: Harness, repo: Path) -> None:
    """main moves, the branch is rebased with the same diff: no second review."""
    from forge import actions, mergequeue

    from conftest import commit_file

    bead = h.bead()
    full_plan(h)
    (repo / "README.md").write_text("# demo\n\nheld by hand so the merge waits\n")
    h.run(merge=True)  # coded and reviewed; the dirty primary keeps it in merge-wait
    assert h.show(bead.id).loop == "merge-wait"
    git(repo, "checkout", "--", "README.md")
    commit_file(repo, "unrelated.txt", "x\n", "main moves on")
    actions.transition(h.project, bead.id, "need-rebase", "forge", reason="asked by the test")
    worktree = h.project.cfg.coder_worktrees()[0]
    git(worktree, "rebase", "-q", "main")
    assert actions.handoff(h.project, bead.id, cwd=worktree).ok
    assert h.show(bead.id).loop == "rebased"
    assert mergequeue.check_rebased(h.project, h.show(bead.id)) == "pass"
    got = h.show(bead.id)
    assert got.loop == "merge-wait" and got.round == 1
    assert "The rebase did not change the diff; no new review needed." in got.notes
    reviews = [c for c in h.engines.calls() if c["role"] == "reviewer"]
    h.run(merge=True)
    assert h.show(bead.id).loop == "accept"
    assert len([c for c in h.engines.calls() if c["role"] == "reviewer"]) == len(reviews)


def test_the_gate_failing_only_on_the_merged_tree_sends_the_bead_back(
    h: Harness, repo: Path
) -> None:
    """The branch passes the gate alone, but not once merged with what main
    has gained meanwhile (the gate here is `test ! -f FAIL`)."""
    from forge import mergequeue

    from conftest import commit_file

    bead = h.bead()
    full_plan(h)
    (repo / "README.md").write_text("# demo\n\nheld by hand so the merge waits\n")
    h.run(merge=True)
    assert h.show(bead.id).loop == "merge-wait"
    git(repo, "checkout", "--", "README.md")
    main_before = git(repo, "rev-parse", "HEAD")
    # Make the merged tree fail without touching the branch: the gate now also
    # forbids the file the branch adds.
    stricter = (
        (repo / "forge.toml")
        .read_text()
        .replace('gate = "test ! -f FAIL"', f'gate = "test ! -f FAIL && test ! -f {bead.id}.txt"')
    )
    commit_file(repo, "forge.toml", stricter, "a stricter gate on main")
    main_before = git(repo, "rev-parse", "HEAD")
    project = Project.for_config(config_mod.load(repo / "forge.toml"), tracker=h.project.tracker)
    outcome = mergequeue.merge_one(project, project.tracker.show(bead.id))
    assert outcome.status == "gate-failed", outcome
    got = project.tracker.show(bead.id)
    assert (got.loop, got.assignee) == ("rebase", "Ralph")
    assert "fails once it is merged with main" in got.notes
    assert git(repo, "rev-parse", "HEAD") == main_before  # main did not move


def test_a_busy_primary_checkout_makes_the_queue_wait(h: Harness, repo: Path) -> None:
    bead = h.bead()
    full_plan(h)
    (repo / "README.md").write_text("# demo\n\nedited by hand, not committed\n")
    h.run(merge=True)
    assert h.show(bead.id).loop == "merge-wait"
    assert "merge    waiting: the primary checkout has modified tracked files: README.md" in h.log()
    git(repo, "checkout", "--", "README.md")
    git(repo, "checkout", "-q", "-b", "scratch")
    h.run(merge=True)
    assert h.show(bead.id).loop == "merge-wait"
    assert "the primary checkout is on scratch, not main" in h.log()
    git(repo, "checkout", "-q", "main")
    h.run(merge=True)
    assert h.show(bead.id).loop == "accept"


def test_changes_under_beads_and_forge_do_not_block_a_merge(h: Harness, repo: Path) -> None:
    (repo / ".forge").mkdir(exist_ok=True)
    (repo / ".forge" / "precedents.md").write_text("# Precedents\n")
    git(repo, "add", "-f", ".forge/precedents.md")
    git(repo, "commit", "-q", "-m", "track precedents")
    (repo / ".forge" / "precedents.md").write_text("# Precedents\n\n- a new rule\n")
    bead = h.bead()
    full_plan(h)
    h.run(merge=True)
    assert h.show(bead.id).loop == "accept"


def test_a_branch_that_changed_after_review_is_not_merged(h: Harness, repo: Path) -> None:
    from forge import mergequeue

    bead = h.bead()
    full_plan(h)
    (repo / "README.md").write_text("# demo\n\nheld by hand so the merge waits\n")
    h.run(merge=True)
    assert h.show(bead.id).loop == "merge-wait"
    git(repo, "checkout", "--", "README.md")
    worktree = h.project.cfg.coder_worktrees()[0]
    (worktree / "sneaky.txt").write_text("added after the review\n")
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", "after review")
    outcome = mergequeue.merge_one(h.project, h.show(bead.id))
    assert outcome.status == "parked" and "changed after it was reviewed" in outcome.detail
    assert h.show(bead.id).loop == "parked"
    assert not (repo / "sneaky.txt").exists()


# ---- regressions from the milestone 2-3 review ---------------------------------------------


def test_a_limit_on_the_local_route_waits_too(h: Harness) -> None:
    """A 429 from the local server must not start a session per tick."""
    bead = h.bead(labels=["tier:trivial"])
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"replay": "claude-rate-limit.jsonl"}]})
    d = h.dispatcher(router=local_router(h, up=True), clock=lambda: 1795836000.0)
    d.router._clock = d.clock
    assert d.run(once=True, max_sessions=6) == 0
    # One try on the local model, one on the cloud route that stands in for it
    # (which is limited as well in this test), and then it waits: not six.
    calls = h.engines.calls()
    assert len(calls) == 2
    assert "ANTHROPIC_BASE_URL" in calls[0]["env"] and "ANTHROPIC_BASE_URL" not in calls[1]["env"]
    assert h.sessions() == [] and h.show(bead.id).loop == "coding"
    assert {e["provider"] for e in h.events("rate_limit")} == {"local", "claude"}
    assert "waiting  " in h.log()


def test_an_error_while_starting_a_session_does_not_stop_the_loop(h: Harness, monkeypatch) -> None:
    from forge.engines.claude import ClaudeEngine

    bad, good = h.bead("Cannot start", priority=0), h.bead("Fine", priority=1, labels=["tier:hard"])

    real = ClaudeEngine.launch

    def launch(self, spec):
        if spec.bead == bad.id:
            raise OSError(28, "No space left on device")
        return real(self, spec)

    monkeypatch.setattr(ClaudeEngine, "launch", launch)
    h.engines.plan({"match": {"role": "coder"}, "steps": code()})
    for _ in range(3):  # the live loop retries on every pass; three failures park the bead
        h.run()
    assert "Handed off by Ralph" in h.show(good.id).notes  # the other bead was not held up
    got = h.show(bad.id)
    assert (got.loop, got.assignee) == ("parked", "sam")
    assert "forge could not start a session" in got.notes and "No space left" in got.notes
    assert any("could not start a session" in text and sound for text, sound in h.notes)


def test_a_damaged_limits_file_is_ignored(h: Harness) -> None:
    h.bead()
    path = h.project.cfg.state_dir / "limits.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    h.engines.plan({"match": {"role": "coder"}, "steps": code()})
    for junk in (b'{"claude": "oops", "codex": {"until": "soon"}}', b"\xff\xfe\x00junk", b"[1, 2]"):
        path.write_bytes(junk)
        d = h.dispatcher()
        assert d.limits.all_active() == {}
        assert d.router.choose("coder", "standard").route is not None
    h.run(max_sessions=1)
    assert len(h.engines.calls()) == 1


def test_a_single_pass_fails_when_bd_cannot_be_read(
    bd_project: Project, engines: FakeEngines, tmp_path: Path, monkeypatch
) -> None:
    fail = tmp_path / "fail"
    fail.write_text("50")
    monkeypatch.setenv("FAKE_BD_FAIL", str(fail))
    d = Harness(bd_project, engines).dispatcher()
    assert d.run(once=True) == 75


def test_stored_findings_are_acted_on_without_another_session(h: Harness) -> None:
    """The reviewer submitted findings and then something failed: the next
    pass concludes the review from the file instead of paying for a second one."""
    from forge import review

    bead = h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    assert h.show(bead.id).loop == "review"
    assert review.submit_findings(h.project, bead.id, NO_FINDINGS, reviewer="by hand").ok
    h.run()
    assert h.show(bead.id).loop == "merge-wait"
    assert [c["role"] for c in h.engines.calls()] == ["coder"]


def test_follow_ups_are_not_filed_twice_when_filing_fails_halfway(h: Harness, monkeypatch) -> None:
    from forge import review

    bead = h.bead()
    review_plan(
        h,
        {
            "match": {"role": "reviewer"},
            "steps": review_with(
                finding(title="First extra"), finding(title="Second extra", line=2)
            ),
        },
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "follow_up"), ("r1-2", "follow_up"))},
    )
    real = review.file_follow_up
    calls = {"n": 0}

    def flaky(project, bead, finding):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("bd is locked")
        return real(project, bead, finding)

    monkeypatch.setattr(review, "file_follow_up", flaky)
    h.run()
    monkeypatch.setattr(review, "file_follow_up", real)
    h.run()
    titles = sorted(b.title for b in h.project.tracker.list(labels=["forge:follow-up"]))
    assert titles == ["First extra", "Second extra"]
    assert h.show(bead.id).loop == "merge-wait"
    assert [s["role"] for s in h.sessions()].count("judge") == 1


def test_confirmed_findings_are_still_shown_after_a_park_and_a_plain_reassign(
    repo: Path, engines
) -> None:
    from forge.beads import Update

    h = harness_with(repo, engines, "", replace=("[review]\n", "[review]\nmax_rounds = 1\n"))
    bead = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer"}, "steps": review_with(finding())},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": [{"say": "looking"}]},
    )
    h.run()
    assert h.show(bead.id).loop == "parked"
    h.project.tracker.update(
        bead.id, Update(assignee="Ralph", if_assignee="sam", note="sam: fix it")
    )
    h.run(max_sessions=1)
    prompt = [c for c in engines.calls() if c["role"] == "coder"][1]["argv"][1]
    assert "Review round 1 confirmed the findings below" in prompt
    assert "**r1-1** [P0] `hello.txt:1`: Greets the wrong planet" in prompt
    assert "sam: fix it" in prompt


def test_work_left_in_a_detached_worktree_is_kept_on_a_rescue_branch(h: Harness) -> None:
    cfg = h.project.cfg
    worktree = cfg.coder_worktrees()[0]
    git(cfg.primary, "worktree", "add", "-q", "--detach", str(worktree), "main")
    (worktree / "precious.txt").write_text("not committed anywhere\n")
    bead = h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    rescued = [
        b for b in git(cfg.primary, "branch", "--list", "forge/rescued-*").split() if b != "*"
    ]
    assert len(rescued) == 1
    assert "precious.txt" in git(cfg.primary, "ls-tree", "--name-only", rescued[0])
    assert "saved uncommitted work on forge/rescued-coder-1-" in h.log()
    assert h.show(bead.id).loop == "review"


def test_deciding_to_review_again_really_reviews_again(h: Harness) -> None:
    from forge import actions

    bead = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {
            "match": {"role": "judge"},
            "steps": rule(("r1-1", "spec_question"), question="World or Mars?"),
        },
        {"match": {"role": "reviewer", "n": 2}, "steps": review_with()},
    )
    h.run()
    assert h.show(bead.id).loop == "escalated"
    assert actions.decide(h.project, bead.id, "The spec is fine; look again.", outcome="review").ok
    h.run()
    assert h.show(bead.id).loop == "merge-wait"
    assert len([c for c in h.engines.calls() if c["role"] == "reviewer"]) == 2


# ---- reporting state changes -----------------------------------------------------------------


def test_every_state_change_after_start_is_reported_once(h: Harness) -> None:
    from forge import actions

    old = h.bead("Moved before forge started")
    actions.transition(h.project, old, "claim", "forge")
    actions.park(h.project, old.id, "waiting for an answer", role="forge")
    bead = h.bead(priority=0)
    review_plan(
        h,
        {"match": {"role": "reviewer"}, "steps": review_with(finding())},
        {
            "match": {"role": "judge"},
            "steps": rule(("r1-1", "spec_question"), question="World or Mars?"),
        },
    )
    seen: list[dict] = []
    d = h.dispatcher(report=seen.append)
    d.session_cap = 3
    assert d.run(once=True, max_sessions=3) == 0
    mine = [(e["bead"], e["source"], e["target"]) for e in seen if e["bead"] == bead.id]
    assert mine == [
        (bead.id, "new", "coding"),
        (bead.id, "coding", "review"),  # made by the agent's own `forge handoff`
        (bead.id, "review", "judge"),
        (bead.id, "judge", "escalated"),
    ]
    assert all(e["bead"] != old.id for e in seen), "an event from before start-up was reported"


def test_a_failing_reporter_does_not_disturb_the_loop(h: Harness) -> None:
    bead = h.bead()

    def broken(event: dict) -> None:
        raise RuntimeError("telegram is down")

    h.engines.plan({"match": {"role": "coder"}, "steps": code()})
    d = h.dispatcher(report=broken)
    assert d.run(once=True, max_sessions=1) == 0
    assert h.show(bead.id).loop == "review"


def test_the_loop_outlives_an_error_in_a_pass(h: Harness) -> None:
    """The old loop had to survive a killed `sleep`; this one survives any
    exception in a pass, says so once, and goes on."""
    d = h.dispatcher()
    calls = []
    real_tick = d.tick

    def tick(**kw):
        calls.append(1)
        if len(calls) <= 2:
            raise RuntimeError("bd printed half a line")
        if len(calls) == 4:
            d.stop.set()
        return real_tick(**kw)

    d.tick = tick  # type: ignore[method-assign]
    d.wait = lambda: None  # type: ignore[method-assign]
    assert d.run() == 130  # ended by the stop, not by the errors
    assert len(calls) == 4
    notices = [e["text"] for e in h.events("notice") if "dispatcher error" in e["text"]]
    assert len(notices) == 1 and "bd printed half a line" in notices[0]


def test_the_round_is_never_reset_and_the_limit_counts_from_the_humans_decision(
    repo: Path, engines
) -> None:
    from forge import actions

    h = harness_with(repo, engines, "", replace=("[review]\n", "[review]\nmax_rounds = 1\n"))
    bead = h.bead()
    fix = [
        {"run": ["sh", "-c", 'echo again >> hello.txt && git commit -qam "[$FORGE_BEAD] again"']},
        {"run": HANDOFF},
    ]
    review_plan(
        h,
        {"match": {"role": "coder"}, "steps": fix},
        {"match": {"role": "reviewer"}, "steps": review_with(finding())},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "judge", "n": 2}, "steps": rule(("r2-1", "blocks"))},
    )
    h.run()
    first = h.show(bead.id)
    assert (first.loop, first.round) == ("parked", 1)  # one round allowed, one used
    assert actions.decide(h.project, bead.id, "Fix it; greet the right planet.").ok
    assert h.show(bead.id).round == 1  # the old loop went back to 0 here
    h.run()
    second = h.show(bead.id)
    # The decision bought exactly one more round: round 2 ran, and its failure
    # is the limit again. The number kept counting.
    assert (second.loop, second.round) == ("parked", 2), h.log()
    assert "Review round 2 started" in second.notes
    assert h.project.store.bead_state(bead.id)["rounds_base"] == 1


def test_changes_under_dot_forge_and_dot_beads_do_not_make_the_primary_busy(
    h: Harness, repo: Path
) -> None:
    (repo / ".forge").mkdir(exist_ok=True)
    (repo / ".forge" / "precedents.md").write_text("- old rule\n")
    (repo / ".beads").mkdir(exist_ok=True)
    (repo / ".beads" / "issues.jsonl").write_text("{}\n")
    git(repo, "add", "-f", ".forge/precedents.md", ".beads/issues.jsonl")
    git(repo, "commit", "-q", "-m", "track the precedents and the bead export")
    bead = h.bead()
    full_plan(h)
    # what forge and bd themselves write while the loop runs
    (repo / ".forge" / "precedents.md").write_text("- old rule\n- a new ruling\n")
    (repo / ".beads" / "issues.jsonl").write_text("{}\n{}\n")
    assert git(repo, "status", "--porcelain", "--untracked-files=no") != ""
    h.run(merge=True)
    assert h.show(bead.id).loop == "accept", h.log()
    assert "merge    waiting" not in h.log()


def test_three_coders_two_reviews_then_serial_merges(repo: Path, engines: FakeEngines) -> None:
    h = harness_with(repo, engines, "", replace=("coder = 2", "coder = 3\nreviewer = 2"))
    beads = [h.bead(f"Create file {i}") for i in range(3)]
    engines.plan(
        *[
            {"match": {"role": "coder", "bead": b.id}, "steps": code(f"{b.id}.txt", b.title)}
            for b in beads
        ],
        {"match": {"role": "reviewer"}, "steps": [{"sleep": 0.5}, *review_with()]},
    )
    h.run(max_sessions=3)
    assert {r["slot"] for r in h.sessions()} == {"coder-1", "coder-2", "coder-3"}
    rows = h.dispatcher().preview()
    assert [r["slot"] for r in rows] == ["review", "review-2", ""]
    assert rows[-1]["wait"] == "waits for a free slot"
    h.run(merge=True)
    sessions = [s for s in h.sessions() if s["role"] == "reviewer"]
    assert len(sessions) == 3
    assert {s["slot"] for s in sessions} == {"review", "review-2"}
    events = [
        e["type"]
        for e in h.project.store.events()
        if e.get("role") == "reviewer" and e["type"] in ("session_started", "session_ended")
    ]
    assert events[:3] == ["session_started", "session_started", "session_ended"]
    assert {Path(c["cwd"]) for c in engines.calls() if c["role"] == "reviewer"} == set(
        h.project.cfg.reviewer_worktrees()
    )
    merges = [line.split()[2:] for line in h.lines if line.split()[1:2] == ["merge"]]
    assert [parts[1] for parts in merges] == ["trial", "merged:"] * 3
    assert all(start[0] == end[0] for start, end in zip(merges[::2], merges[1::2], strict=True))
    for b in beads:
        assert (repo / f"{b.id}.txt").read_text() == b.title


def test_judges_and_reviewers_share_capacity(repo: Path, engines: FakeEngines) -> None:
    from forge.dispatcher import Job

    h = harness_with(repo, engines, "", replace=("coder = 2", "coder = 2\nreviewer = 2"))
    d = h.dispatcher()
    judge = Job("judge", "judge", h.bead(), "standard")
    review = Job("review", "reviewer", h.bead(), "standard")
    d.running["review"] = judge
    assert d.free_slot(review) == "review-2"
    d.running["review-2"] = review
    assert d.free_slot(judge) is None
    del d.running["review"]
    assert d.free_slot(judge) == "review"
