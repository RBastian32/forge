"""The milestone 9 checks as they act in the live flow: secret scan, flaky
tests, tests-first proof, spec check, context pack, lessons, mutation testing
and the gate on a base branch that moved."""

from __future__ import annotations

import json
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
    '\n[tests]\nfirst = "{mode}"\npatterns = ["*.check.sh"]\n'
    "command = \"sh -c 'for f in {{files}}; do sh $f || exit 1; done'\"\n"
)


def first_tests_harness(repo: Path, engines: FakeEngines, mode: str) -> Harness:
    return harness_with(
        repo, engines, TESTS_FIRST.format(mode=mode), ('[tests]\nfirst = "off"\n', "")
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
