"""The milestone 9 checks as they act in the live flow: secret scan, flaky
tests, tests-first proof, spec check, context pack, lessons, mutation testing
and the gate on a base branch that moved."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from test_dispatcher import HANDOFF, Harness, code, finding, harness_with, review_with, rule
from test_dispatcher import h as h  # noqa: F401

from forge import actions, mergequeue
from forge.api import Project

from conftest import FakeEngines, commit_file, git, write_script

TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"[:36]


@pytest.fixture
def bead(project: Project):
    b = project.tracker.create(
        "Add a greeting", acceptance="1. prints hello", assignee="Ralph", labels=["tier:standard"]
    )
    actions.transition(project, b, "claim", "forge")
    return project.tracker.show(b.id)


@pytest.fixture
def branch(worktree: Path, bead) -> Path:
    git(worktree, "checkout", "-q", "-b", f"feat/add-a-greeting-{bead.id}", "main")
    commit_file(worktree, "hello.txt", "hello\n")
    return worktree


# ---- secrets ---------------------------------------------------------------------------


def test_a_secret_in_the_diff_stops_the_handoff_without_showing_it(project, bead, branch) -> None:
    commit_file(branch, "settings.py", f'GITHUB = "{TOKEN}"\n', "config")
    result = actions.handoff(project, bead.id, cwd=branch)
    assert not result.ok and result.code == 2
    assert "settings.py" in result.message and "GitHub token" in result.message
    assert TOKEN not in result.message and TOKEN not in json.dumps(result.data)
    assert project.tracker.show(bead.id).loop == "coding"
    assert not [e for e in project.store.events() if e["type"] == "gate"]  # no gate was paid for
    assert TOKEN not in (project.cfg.state_dir / "events.jsonl").read_text()
    # Deleting the file in a later commit is not enough: the commit that added
    # it is still in the history that would be merged.
    git(branch, "rm", "-q", "settings.py")
    git(branch, "commit", "-q", "-m", "remove")
    assert not actions.handoff(project, bead.id, cwd=branch).ok
    # Rewriting the history removes it for real.
    git(branch, "reset", "-q", "--hard", "HEAD~2")
    assert actions.handoff(project, bead.id, cwd=branch).ok


def test_a_secret_that_is_removed_before_the_handoff_is_not_reported(project, bead, branch) -> None:
    (branch / "settings.py").write_text(f'GITHUB = "{TOKEN}"\n')
    (branch / "settings.py").unlink()
    commit_file(branch, "other.txt", "fine\n")
    assert actions.handoff(project, bead.id, cwd=branch).ok


def test_the_merge_queue_scans_too(project, bead, branch, repo) -> None:
    assert actions.handoff(project, bead.id, cwd=branch).ok
    actions.transition(project, bead.id, "pass", "forge")
    commit_file(branch, "late.py", f'TOKEN = "{TOKEN}"\n', "added after review")
    head = git(branch, "rev-parse", "HEAD")
    project.store.set_bead_state(bead.id, reviewed_head=head, head=head)
    outcome = mergequeue.merge_one(project, project.tracker.show(bead.id))
    assert outcome.status == "parked" and "possible secret" in outcome.detail
    assert TOKEN not in outcome.detail and TOKEN not in project.tracker.show(bead.id).notes
    assert not (repo / "late.py").exists()


# ---- flaky tests -------------------------------------------------------------------------

FLAKY_GATE = (
    "test -f .seen || { touch .seen; echo 'FAILED tests/test_net.py::test_fetch - timeout'; "
    "exit 1; }"
)


def test_a_gate_that_passes_on_a_rerun_hands_off_and_lists_the_flaky_test(
    repo: Path, engines: FakeEngines
) -> None:
    h = harness_with(repo, engines, "", ('gate = "test ! -f FAIL"', f'gate = "{FLAKY_GATE}"'))
    bead = h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    assert h.show(bead.id).loop == "review"
    assert h.project.store.bead_state(bead.id).get("gate_failures", 0) == 0
    listed = json.loads((h.project.cfg.forge_dir / "flaky.json").read_text())
    assert "tests/test_net.py::test_fetch" in json.dumps(listed)
    (gate,) = h.events("gate")
    assert gate["passed"] is True and gate["flaky"] == ["tests/test_net.py::test_fetch"]


def test_a_flaky_failure_on_the_base_never_files_broken_main(
    repo: Path, engines: FakeEngines
) -> None:
    h = harness_with(repo, engines, "", ('gate = "test ! -f FAIL"', f'gate = "{FLAKY_GATE}"'))
    bead = h.bead()
    actions.transition(h.project, bead, "claim", "forge")
    result = actions.block(h.project, bead.id, "test_fetch fails on main", role="forge")
    assert not result.ok and "main passes the gate" in result.message
    assert h.project.tracker.list(labels=["broken-main"]) == []


# ---- tests first -------------------------------------------------------------------------

TESTS_FIRST = (
    '\n[tests]\nfirst = "{mode}"\ntester = []\npatterns = ["*.check.sh"]\n'
    "command = \"sh -c 'for f in {{files}}; do sh $f || exit 1; done'\"\n"
)


def first_tests_harness(repo: Path, engines: FakeEngines, mode: str) -> Harness:
    return harness_with(
        repo, engines, TESTS_FIRST.format(mode=mode), ('[tests]\nfirst = "off"\ntester = []\n', "")
    )


def with_test(test_body: str) -> list[dict]:
    script = (
        f"printf '%s\\n' '{test_body}' > hello.check.sh && echo hello > hello.txt && "
        'git add -A && git commit -q -m "[$FORGE_BEAD] hello with its test"'
    )
    return [{"run": ["sh", "-c", script]}, {"run": HANDOFF}]


def test_new_tests_that_fail_on_the_base_are_proof(repo: Path, engines: FakeEngines) -> None:
    h = first_tests_harness(repo, engines, "require")
    bead = h.bead()
    engines.plan(
        {"match": {"role": "coder"}, "steps": with_test("test -f hello.txt")},
        {"match": {"role": "reviewer"}, "steps": [{"say": "x"}]},
    )
    h.run(max_sessions=2)
    got = h.show(bead.id)
    assert got.loop == "review" and "Tests first: proved." in got.notes
    assert h.project.store.bead_state(bead.id)["tests_first"]["status"] == "proved"
    reviewer = next(c for c in engines.calls() if c["role"] == "reviewer")
    assert "its new tests fail on the base commit, as they should" in reviewer["argv"][1]
    assert git(h.project.cfg.primary, "worktree", "list").count("\n") <= 3  # the temp one is gone


def test_tests_that_already_pass_on_the_base_are_refused_when_required(
    repo: Path, engines: FakeEngines
) -> None:
    h = first_tests_harness(repo, engines, "require")
    bead = h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": with_test("true")})
    h.run(max_sessions=1)
    assert h.show(bead.id).loop == "coding"
    (run,) = [r for r in engines.runs() if r["cmd"][:2] == ["forge", "handoff"]]
    assert run["code"] == 2 and "Write a test that fails without your change" in run["err"]


def test_in_warn_mode_the_reviewer_is_told_and_the_handoff_goes_through(
    repo: Path, engines: FakeEngines
) -> None:
    h = first_tests_harness(repo, engines, "warn")
    bead = h.bead()
    engines.plan(
        {"match": {"role": "coder"}, "steps": with_test("true")},
        {"match": {"role": "reviewer"}, "steps": [{"say": "x"}]},
    )
    h.run(max_sessions=2)
    assert h.show(bead.id).loop == "review"
    reviewer = next(c for c in engines.calls() if c["role"] == "reviewer")
    assert "ALREADY PASS on the base commit" in reviewer["argv"][1]


# ---- the spec check ------------------------------------------------------------------------


def spec_harness(repo: Path, engines: FakeEngines, mode: str) -> Harness:
    return harness_with(
        repo, engines, f'\n[spec]\ncheck = "{mode}"\n', ('[spec]\ncheck = "off"\n', "")
    )


def test_an_underspecified_bead_is_not_started_and_says_what_is_missing(
    repo: Path, engines: FakeEngines
) -> None:
    h = spec_harness(repo, engines, "require")
    vague = h.bead("Make it nicer", description="Improve the greeting.", acceptance="works well")
    good = h.bead(
        "Add a farewell",
        description="Write farewell.txt. Supported: ASCII names up to 40 characters; "
        "other scripts are out of scope.",
        acceptance="1. farewell.txt says goodbye",
    )
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=2)
    assert {c["bead"] for c in engines.calls()} == {good.id}  # no session for the vague one
    got = h.show(vague.id)
    assert (got.loop, got.assignee, got.status) == ("parked", "sam", "open")
    assert "not specified well enough to start" in got.notes
    assert "numbered" in got.notes and f"forge assign {vague.id}" in got.notes
    assert any("its spec is incomplete" in text for text, _ in h.notes)
    # the human fixes the bead and assigns it again: now it runs
    from forge import speccheck
    from forge.beads import Update

    h.project.tracker.update(
        vague.id,
        Update(
            description="Greet by name. Supported: ASCII names; anything else is out of scope.",
            acceptance="1. prints hello, <name>",
        ),
    )
    assert speccheck.assign(h.project, vague.id).ok
    h.run(max_sessions=3)
    assert any(c["bead"] == vague.id and c["role"] == "coder" for c in engines.calls())


def test_in_warn_mode_the_bead_runs_and_carries_a_note(repo: Path, engines: FakeEngines) -> None:
    h = spec_harness(repo, engines, "warn")
    vague = h.bead("Make it nicer", description="Improve it.", acceptance="works well")
    engines.plan({"match": {"role": "coder"}, "steps": [{"say": "x"}]})
    h.run(max_sessions=1)
    assert engines.calls()[0]["bead"] == vague.id
    assert h.show(vague.id).notes.count("Spec check (warning)") == 1


# ---- context pack and lessons ---------------------------------------------------------------


def test_the_coder_is_told_which_files_the_bead_probably_touches(
    repo: Path, engines: FakeEngines
) -> None:
    commit_file(repo, "greeter.py", "def greet_planet(name):\n    return name\n", "code")
    commit_file(repo, "tests/test_greeter.py", "from greeter import greet_planet\n", "test")
    h = harness_with(repo, engines, "", ("[context]\npack = false\n", ""))
    h.bead("Fix greet_planet", description="`greet_planet` returns the bare name.")
    engines.plan({"match": {"role": "coder"}, "steps": [{"say": "x"}]})
    h.run(max_sessions=1)
    prompt = engines.calls()[0]["argv"][1]
    assert "## Files this bead probably touches" in prompt
    assert "greeter.py" in prompt and "tests/test_greeter.py" in prompt


def test_a_confirmed_finding_becomes_a_lesson_the_next_coder_reads(h: Harness) -> None:  # noqa: F811
    from forge import lessons

    first = h.bead(priority=1)
    h.engines.plan(
        {"match": {"role": "coder", "bead": first.id}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with(finding())},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "blocks"))},
    )
    h.run(max_sessions=3)
    learned = lessons.load(h.project.cfg)
    assert len(learned) == 1 and "Greets the wrong planet" in learned[0]
    second = h.bead("Another bead", priority=0)
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"say": "x"}]})
    h.run(max_sessions=2)  # two slots: the returned bead and the new one
    prompt = next(c for c in h.engines.calls() if c["bead"] == second.id)["argv"][1]
    assert "## Lessons from earlier reviews in this project" in prompt
    assert "Greets the wrong planet" in prompt
    # the judge's precedents are a different file and were not touched
    assert not h.project.cfg.precedents_path.exists()


# ---- mutation testing ------------------------------------------------------------------------


def test_surviving_mutants_of_a_hard_bead_become_non_blocking_findings(
    repo: Path, engines: FakeEngines, fake_bin: Path
) -> None:
    write_script(
        fake_bin / "mutmut",
        "if sys.argv[1] == 'run':\n    sys.exit(2)\n"
        "print('Survived 🙁 (2)\\n\\n---- calc.py (2) ----\\n\\n1, 4\\n')\n",
    )
    h = harness_with(
        repo,
        engines,
        '\n[mutation]\nenabled = true\ncommand = "mutmut run --paths-to-mutate {files}"\n'
        'results = "mutmut results"\n[routing.hard.reviewer]\nengine = "claude"\n'
        'model = "claude-opus-5-5"\n',
    )
    hard = h.bead("Add calc", labels=["tier:hard"])
    plain = h.bead("Plain one")
    step = (
        'echo "def add(a, b): return a + b" > calc.py && git add -A && '
        'git commit -q -m "[$FORGE_BEAD] calc"'
    )
    engines.plan(
        {
            "match": {"role": "coder", "bead": hard.id},
            "steps": [{"run": ["sh", "-c", step]}, {"run": HANDOFF}],
        },
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    got = h.show(hard.id)
    assert got.loop == "accept", h.log()
    assert "Mutation testing: 2 mutant(s) survive; 2 non-blocking finding(s) added" in got.notes
    from forge import review

    listed = review.findings_list(h.project, hard.id).data["findings"]
    assert [f["severity"] for f in listed] == ["P1", "P1"]
    assert all("mutant survives in calc.py" in f["title"] for f in listed)
    assert "Mutation testing" not in h.show(plain.id).notes  # only the hard tier
    assert h.log().index(f"mutation {hard.id}") < h.log().index(f"merge    {hard.id}")


# ---- the gate on a base branch that moved ------------------------------------------------------


def main_gate_harness(repo: Path, engines: FakeEngines) -> Harness:
    return harness_with(repo, engines, "", ("gate_main = false", "gate_main = true"))


def settle(h: Harness) -> None:
    """Let the dispatcher do its code-only work (checks, merges); start no session."""
    import time

    d = h.dispatcher(merge=True)
    d.acquire_lock()
    try:
        quiet = 0
        for _ in range(400):
            did = d.tick(allow_start=False)
            quiet = 0 if (did or d.running) else quiet + 1
            if quiet >= 2:
                return
            time.sleep(0.05)
        raise AssertionError(f"never settled: {h.log()}")
    finally:
        d.shutdown()


def test_a_commit_that_breaks_main_gets_a_bug_at_once(repo: Path, engines: FakeEngines) -> None:
    h = main_gate_harness(repo, engines)
    settle(h)  # the first look at main: the gate passes
    assert h.project.tracker.list(labels=["broken-main"]) == []
    assert [e["passed"] for e in h.events("gate") if e["where"] == "main"] == [True]
    commit_file(repo, "FAIL", "broken by hand\n", "oops")
    settle(h)
    (bug,) = h.project.tracker.list(labels=["broken-main"])
    assert bug.priority == 0 and bug.assignee == "Ralph" and "main fails the gate" in bug.title
    assert "Found by forge's gate on main" in bug.description
    assert any("main fails the gate at" in text and sound for text, sound in h.notes)
    # the same commit is not gated again
    before = len(h.events("gate"))
    settle(h)
    assert len(h.events("gate")) == before


def test_forges_own_merge_is_not_gated_a_second_time(repo: Path, engines: FakeEngines) -> None:
    h = main_gate_harness(repo, engines)
    bead = h.bead()
    engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    assert h.show(bead.id).loop == "accept"
    where = [e["where"] for e in h.events("gate")]
    assert where.count("main") == 1  # only the first look, before the merge
    assert where.count("merge") == 1
    seen = json.loads((h.project.cfg.state_dir / "main.json").read_text())
    assert seen["sha"] == git(repo, "rev-parse", "HEAD") and seen["by"] == "merge"


# ---- pause, drain, quiet hours -------------------------------------------------------------


def test_pause_stops_new_sessions_but_not_merges(h: Harness, repo: Path) -> None:  # noqa: F811
    from forge import control

    done = h.bead("Already reviewed", priority=0)
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run()  # merges are held by the harness: the bead waits in the queue
    assert h.show(done.id).loop == "merge-wait"
    waiting = h.bead("Not started yet", priority=1)
    assert control.pause(h.project, "going to lunch").ok
    before = len(h.engines.calls())
    h.run(merge=True)
    assert len(h.engines.calls()) == before  # nothing new was started
    assert h.show(done.id).loop == "accept"  # the merge still happened
    assert "paused: going to lunch; no new sessions start" in h.log()
    assert control.resume(h.project).ok
    h.run(merge=True, max_sessions=1)
    assert h.engines.calls()[-1]["bead"] == waiting.id


def test_drain_lets_forge_run_stop_by_itself(h: Harness) -> None:  # noqa: F811
    from forge import control

    h.bead()
    assert control.drain(h.project).ok
    d = h.dispatcher()
    assert d.run(once=False) == 0  # not --once: it leaves because it is drained
    assert "drained" in h.log() and h.engines.calls() == []
    assert control.read(h.project.store).drain is False  # the next run starts normally


def test_quiet_hours_can_hold_sessions_and_always_mute_the_sound(
    repo: Path, engines: FakeEngines
) -> None:
    import time

    h = harness_with(repo, engines, '\n[quiet]\nhours = "23:00-07:00"\npause_sessions = true\n')
    bead = h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    night = time.mktime((2026, 11, 29, 2, 30, 0, 0, 0, -1))
    d = h.dispatcher(clock=lambda: night)
    assert d.run(once=True) == 0
    assert engines.calls() == [] and "quiet hours (23:00-07:00)" in h.log()
    d.notify("something needs you", sound=True)
    assert h.notes[-1] == ("something needs you", False)  # delivered, silently
    noon = time.mktime((2026, 11, 29, 12, 0, 0, 0, 0, -1))
    d2 = h.dispatcher(clock=lambda: noon)
    d2.notify("now with sound", sound=True)
    assert h.notes[-1] == ("now with sound", True)
    assert d2.run(once=True, max_sessions=1) == 0
    assert [c["bead"] for c in engines.calls()] == [bead.id]


# ---- budgets ---------------------------------------------------------------------------------


def budget_harness(repo: Path, engines: FakeEngines, tmp_path: Path, extra: str) -> Harness:
    ledger = tmp_path / "shared-ledger.jsonl"
    return harness_with(repo, engines, f'\n[spend]\nledger = "{ledger}"\n{extra}')


def test_every_session_is_written_to_the_shared_ledger(
    repo: Path, engines: FakeEngines, tmp_path: Path
) -> None:
    h = budget_harness(repo, engines, tmp_path, "")
    bead = h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": [*code(), {"result": {"cost": 0.4}}]})
    h.run(max_sessions=1)
    (row,) = [json.loads(x) for x in (tmp_path / "shared-ledger.jsonl").read_text().splitlines()]
    assert row["bead"] == bead.id and row["provider"] == "claude" and row["cost_usd"] == 0.4
    assert row["project"] == str(h.project.cfg.primary)


def test_a_bead_over_its_budget_is_parked_for_the_human(
    repo: Path, engines: FakeEngines, tmp_path: Path
) -> None:
    h = budget_harness(repo, engines, tmp_path, "per_bead_usd = 1.0\n")
    bead = h.bead()
    engines.plan(
        {"match": {"role": "coder"}, "steps": [{"say": "thinking"}, {"result": {"cost": 1.2}}]}
    )
    h.run()
    got = h.show(bead.id)
    assert (got.loop, got.assignee) == ("parked", "sam")
    assert "budget:" in got.notes and "of its $1.00 budget" in got.notes
    assert len(engines.calls()) == 1  # one session, then the cap
    assert any("parked" in text and sound for text, sound in h.notes)


def test_a_daily_cap_makes_forge_wait_and_warns_before_it_is_reached(
    repo: Path, engines: FakeEngines, tmp_path: Path
) -> None:
    from forge.spend import Ledger

    h = budget_harness(repo, engines, tmp_path, "claude_day_usd = 10.0\nwarn_at = 0.8\n")
    bead = h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    ledger = Ledger(tmp_path / "shared-ledger.jsonl")
    ledger.append(project="/another/project", bead="x-1", provider="claude", cost_usd=8.5)
    h.run(max_sessions=1)
    assert len(engines.calls()) == 1  # still allowed, with a warning
    assert any(text.startswith("Budget warning: claude") for text, _ in h.notes)
    ledger.append(project="/another/project", bead="x-2", provider="claude", cost_usd=2.0)
    other = h.bead("Another bead")
    h.run()
    assert all(c["bead"] != other.id for c in engines.calls())  # the account's day is used up
    assert "budget   " in h.log() and "until tomorrow" in h.log()
    assert any(text.startswith("Budget reached:") for text, _ in h.notes)
    assert h.show(other.id).loop is None and bead


def test_a_hard_bead_does_not_start_on_a_window_that_is_nearly_full(
    repo: Path, engines: FakeEngines, tmp_path: Path
) -> None:
    import os

    h = budget_harness(repo, engines, tmp_path, "")
    home = Path(os.environ["HOME"])
    (home / ".cache" / "herdr-usage").mkdir(parents=True)
    (home / ".cache" / "herdr-usage" / "claude.json").write_text(
        json.dumps({"rate_limits": {"five_hour": {"used_percentage": 92}}})
    )
    heavy = h.bead("Heavy", labels=["tier:hard"], priority=0)
    light = h.bead("Light", priority=1)
    engines.plan({"match": {"role": "coder"}, "steps": [{"say": "x"}]})
    h.run(max_sessions=1)
    assert [c["bead"] for c in engines.calls()] == [light.id]
    assert f"waiting  {heavy.id}: a hard bead does not start while claude's" in h.log()


# ---- the dry run, the live configuration and the small commands ------------------------


def test_a_dry_run_lists_the_jobs_and_a_forecast_and_starts_nothing(
    repo: Path, fast_project: Project, engines: FakeEngines, capsys
) -> None:
    from forge import cli

    fast_project.tracker.create("First", assignee="Ralph", labels=["tier:standard"])
    fast_project.tracker.create("Second", assignee="Ralph", labels=["tier:hard"])
    fast_project.tracker.create("Third", assignee="Ralph", labels=["tier:standard"])
    assert cli.main(["run", "--dry-run", "--project", str(repo), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [j["kind"] for j in data["jobs"]] == ["code", "code", "code"]
    assert [bool(j["slot"]) for j in data["jobs"]] == [True, True, False]  # two coder slots
    assert data["jobs"][2]["wait"] == "waits for a free slot"
    assert data["jobs"][1]["label"] == "cc/claude-opus-5-5"
    assert "est." in data["message"] and "3 job(s) would be considered" in data["message"]
    assert engines.calls() == []
    assert all(b.loop is None for b in fast_project.tracker.list())  # nothing was claimed


def test_an_edited_forge_toml_applies_from_the_next_job(h: Harness, repo: Path) -> None:  # noqa: F811
    import os

    h.bead("One", priority=0)
    h.bead("Two", priority=1)
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"say": "x"}]})
    d = h.dispatcher()
    d.session_cap = 1
    d.acquire_lock()
    d.tick()
    text = (repo / "forge.toml").read_text()
    (repo / "forge.toml").write_text(
        text + '\n[routing.standard.coder]\nmodel = "claude-haiku-5-5"\n'
    )
    os.utime(repo / "forge.toml", (2_000_000_000, 2_000_000_000))
    d.session_cap = 2
    for _ in range(100):
        d.tick()
        if len(h.engines.calls()) >= 2:
            break
        d.wait()
    (repo / "forge.toml").write_text("[project\n")  # broken: the running settings are kept
    os.utime(repo / "forge.toml", (2_000_000_100, 2_000_000_100))
    d.tick()
    d.shutdown()
    models = [c["argv"][c["argv"].index("--model") + 1] for c in h.engines.calls()]
    assert models[0] == "claude-sonnet-5-5" and "claude-haiku-5-5" in models[1:]
    assert "the new settings apply from the next job" in h.log()
    assert "does not load; keeping the old settings" in h.log()
    assert d.cfg.routing.standard.coder.model == "claude-haiku-5-5"


def test_each_slot_has_a_current_log_link_and_the_start_line_names_the_version(
    h: Harness,  # noqa: F811
) -> None:
    from forge import __version__

    h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    link = h.project.cfg.logs_dir / "current-coder-1.jsonl"
    assert link.is_symlink() and link.read_text().startswith('{"type": "forge.session"')
    assert f"forge {__version__} run: demo" in h.lines[0] and "logs " in h.lines[0]


def test_stop_drains_or_with_force_signals_the_dispatcher(
    repo: Path, fast_project: Project, capsys
) -> None:
    import subprocess

    from forge import cli, control

    assert cli.main(["stop", "--project", str(repo)]) == 0
    assert control.read(fast_project.store).drain is True
    assert "forge stop --force" in capsys.readouterr().out
    assert cli.main(["stop", "--force", "--project", str(repo)]) == 1  # nothing is running
    state = fast_project.cfg.state_dir
    state.mkdir(parents=True, exist_ok=True)
    # A pid left behind by a run that died names, by now, some other process:
    # nothing holds the lock, so nothing is signalled.
    bystander = subprocess.Popen(["sleep", "60"])
    try:
        (state / "run.lock").write_text(str(bystander.pid))
        assert cli.main(["stop", "--force", "--project", str(repo)]) == 1
        assert "not running" in capsys.readouterr().err
        assert bystander.poll() is None
    finally:
        bystander.kill()
    # A process that holds the lock, as forge run does, is the one that is told.
    holder = (
        "import fcntl, os, sys, time\n"
        "fh = open(sys.argv[1], 'a+'); fcntl.flock(fh, fcntl.LOCK_EX)\n"
        "fh.seek(0); fh.truncate(); fh.write(str(os.getpid())); fh.flush()\n"
        "print('held', flush=True); time.sleep(60)\n"
    )
    running = subprocess.Popen(
        [sys.executable, "-c", holder, str(state / "run.lock")], stdout=subprocess.PIPE, text=True
    )
    try:
        assert running.stdout is not None and running.stdout.readline().strip() == "held"
        assert cli.main(["stop", "--force", "--project", str(repo)]) == 0
        assert running.wait(timeout=10) == -15  # SIGTERM
    finally:
        running.kill()


def test_a_stopped_forge_run_leaves_no_pid_in_the_lock_file(h: Harness) -> None:  # noqa: F811
    d = h.dispatcher()
    d.acquire_lock()
    lock = h.project.cfg.state_dir / "run.lock"
    assert lock.read_text().strip().isdigit()
    d.shutdown()
    assert lock.read_text() == ""


def test_under_launchd_a_stop_on_purpose_is_a_clean_exit(
    repo: Path, fast_project: Project, monkeypatch
) -> None:
    """Exit 130 would make launchd start forge run again half a minute later."""
    from forge import cli
    from forge.dispatcher import Dispatcher

    monkeypatch.setattr(Dispatcher, "run", lambda self, **kw: 130)
    monkeypatch.setattr(Dispatcher, "install_signals", lambda self: None)
    assert cli.main(["run", "--service", "--project", str(repo)]) == 0
    assert cli.main(["run", "--project", str(repo)]) == 130


def test_a_mutation_run_that_breaks_is_tried_once_and_does_not_hold_the_merges(
    repo: Path, engines: FakeEngines, monkeypatch
) -> None:
    from forge import mutation

    runs = []

    def boom(*args, **kw):
        runs.append(1)
        raise OSError("mutmut is not installed")

    monkeypatch.setattr(mutation, "run", boom)
    h = harness_with(
        repo,
        engines,
        '\n[mutation]\nenabled = true\n[routing.hard.reviewer]\nengine = "claude"\n'
        'model = "claude-opus-5-5"\n',
    )
    hard = h.bead("Add calc", labels=["tier:hard"])
    engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    got = h.show(hard.id)
    assert got.loop == "accept", h.log()
    assert len(runs) == 1
    assert "Mutation testing could not run" in got.notes
    assert [e["status"] for e in h.events("check") if e["what"] == "mutation"] == ["error"]


def test_a_gate_on_main_that_cannot_run_is_said_once_and_not_repeated(
    repo: Path, engines: FakeEngines, monkeypatch
) -> None:
    from forge import actions as actions_mod
    from forge.gate import GateResult

    h = main_gate_harness(repo, engines)
    calls = []

    def broken(project, base, gate):
        calls.append(base)
        raise OSError("no space left on device")

    monkeypatch.setattr(actions_mod, "verify_base", broken)
    settle(h)
    settle(h)
    assert calls == ["main"]
    told = [text for text, _ in h.notes if "could not gate it" in text]
    assert len(told) == 1 and "no space left" in told[0]
    assert h.project.tracker.list(labels=["broken-main"]) == []
    # a gate that times out is not a pass either, and is said too
    commit_file(repo, "later.txt", "x\n", "move main")
    slow = GateResult(passed=False, exit_code=124, seconds=900.0, tail="", command="x")
    monkeypatch.setattr(actions_mod, "verify_base", lambda project, base, gate: slow)
    settle(h)
    settle(h)
    assert len([text for text, _ in h.notes if "timed out" in text]) == 1
    seen = json.loads((h.project.cfg.state_dir / "main.json").read_text())
    assert seen["passed"] is None and "timed out" in seen["error"]


def test_a_bead_that_cannot_be_parked_is_not_announced_as_parked_every_pass(
    repo: Path, engines: FakeEngines, tmp_path: Path
) -> None:
    from forge import spend
    from forge.beads import Update

    h = budget_harness(repo, engines, tmp_path, "per_bead_usd = 1.0\n")
    bead = h.bead()
    h.project.tracker.update(bead.id, Update(add_labels=["loop:blocked"]))
    spend.Ledger(tmp_path / "shared-ledger.jsonl").append(
        project=str(h.project.cfg.primary), bead=bead.id, provider="claude", cost_usd=5.0
    )
    d = h.dispatcher()
    for _ in range(6):
        d.tick()
    assert engines.calls() == []
    about = [text for text, _ in h.notes if bead.id in text]
    assert len(about) <= 1, about
    assert not any("parked" in text for text in about)


def test_the_inbox_answers_a_spec_park_with_forge_assign(repo: Path, engines: FakeEngines) -> None:
    from forge import inbox

    h = spec_harness(repo, engines, "require")
    bead = h.bead("Do something", description="", acceptance="")
    h.run()
    assert h.show(bead.id).loop == "parked"
    (item,) = [i for i in inbox.collect(h.project) if i.bead == bead.id]
    assert f"forge assign {bead.id}" in item.command and "forge decide" not in item.command


def test_config_get_roles_and_export(repo: Path, fake_bd: Path, capsys) -> None:
    from forge import cli

    base = ["--project", str(repo)]
    assert cli.main(["config", "get", "ship.mode", *base]) == 0
    assert capsys.readouterr().out.strip() == "local"
    assert cli.main(["config", "get", "routing.hard.coder.model", *base]) == 0
    assert capsys.readouterr().out.strip() == "claude-opus-5-5"
    assert cli.main(["config", "get", "nope.key", *base]) == 2
    capsys.readouterr()
    assert cli.main(["config", "roles", *base]) == 0
    roles = capsys.readouterr().out
    assert (
        "coder     Ralph        cc/claude-sonnet-5-5 @medium" in roles and "human     sam" in roles
    )
    assert cli.main(["config", "export", *base]) == 0
    exported = dict(line.split("=", 1) for line in capsys.readouterr().out.strip().splitlines())
    assert exported["CODER"] == "Ralph" and exported["SHIP_MODE"] == "local"
    assert exported["BEAD_PREFIX"] == "tst" and exported["PRIMARY"] == str(repo.resolve())
    assert exported["CODER_WORKTREE"].endswith("demo-forge/coder-1")


def test_a_review_method_can_be_named_per_tier(repo: Path, engines: FakeEngines) -> None:
    h = harness_with(repo, engines, '\n[routing.standard]\nreview_skill = "/code-review"\n')
    h.bead()
    engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(max_sessions=2)
    reviewer = next(c for c in engines.calls() if c["role"] == "reviewer")
    assert "run `/code-review` on the change first" in reviewer["argv"][1]
    assert 'forge park "Review not run: <the error>"' in reviewer["argv"][1]


def test_forge_run_reports_state_changes_and_says_when_it_stops(
    repo: Path, fast_project: Project, engines: FakeEngines, monkeypatch
) -> None:
    """The whole path from the command: Telegram on, a bead that parks itself,
    a drain so that `forge run` (not --once) leaves by itself."""
    from faketelegram import TOKEN, FakeTelegram

    from forge import cli, control

    server = FakeTelegram().start()
    try:
        text = (repo / "forge.toml").read_text() + f'\n[telegram]\napi_url = "{server.url}"\n'
        (repo / "forge.toml").write_text(text)
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
        bead = fast_project.tracker.create("Ask me", assignee="Ralph", labels=["tier:standard"])
        engines.plan(
            {
                "match": {"role": "coder"},
                "steps": [
                    {
                        "run": [
                            "forge",
                            "park",
                            "Which unit: metres or feet?",
                            "--option",
                            "Metres",
                            "--option",
                            "Feet",
                        ]
                    }
                ],
            }
        )
        assert cli.main(["run", "--once", "--max-sessions", "1", "--project", str(repo)]) == 0
        assert control.drain(fast_project).ok
        assert cli.main(["run", "--project", str(repo)]) == 0
    finally:
        server.stop()
    texts = [
        payload.get("text", "") for method, payload in server.requests if method == "sendMessage"
    ]
    assert any(bead.id in t and "Which unit: metres or feet?" in t for t in texts), texts
    assert any("forge run stopped for demo (exit 0)" in t for t in texts), texts
    # the session that parked the bead never saw the token
    assert all("TELEGRAM_BOT_TOKEN" not in c["env"] for c in engines.calls())


def test_a_dry_run_says_when_a_job_would_be_routed_around_a_full_provider(
    repo: Path, engines: FakeEngines, capsys
) -> None:
    """What `swap.py auto --dry-run` showed: the swap that would happen."""
    import os

    from forge import cli

    h = harness_with(
        repo,
        engines,
        '\n[rate_limits]\non_limit = "fallback"\n'
        '[[rate_limits.fallback.coder]]\nengine = "codex"\n',
    )
    usage = Path(os.environ["HOME"]) / ".cache" / "herdr-usage"
    usage.mkdir(parents=True)
    (usage / "claude.json").write_text(
        json.dumps({"rate_limits": {"five_hour": {"used_percentage": 93}}})
    )
    h.bead()
    assert cli.main(["run", "--dry-run", "--project", str(repo), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    (job,) = data["jobs"]
    assert job["source"] == "auto-swap" and job["label"].startswith("codex")
    assert "claude is nearly full" in job["note"]
    assert "auto-swap: claude is nearly full" in data["message"]
    assert engines.calls() == []
