"""Tests written first: a tester session before the coder, and the guard on its files."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_dispatcher import HANDOFF, Harness, code, finding, harness_with, review_with, rule

from forge import questions
from forge.dispatcher import Job

from conftest import FakeEngines

# The shared test configuration turns the tester off; these tests turn it on.
ON = ('[tests]\nfirst = "off"\ntester = []\n', '[tests]\nfirst = "off"\n')
TEST_FILE = "tests/test_greeting.py"
WRITE_TESTS = [
    {"commit": {"path": TEST_FILE, "text": "def test_hello():\n    ...\n", "message": "tests"}},
]


@pytest.fixture
def ht(repo: Path, engines: FakeEngines) -> Harness:
    return harness_with(repo, engines, "", replace=ON)


def roles(h: Harness) -> list[str]:
    return [s["role"] for s in h.sessions()]


def test_the_tester_writes_the_tests_before_the_coder_starts(ht: Harness) -> None:
    bead = ht.bead()
    ht.engines.plan(
        {"match": {"role": "tester"}, "steps": WRITE_TESTS},
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    ht.run()
    assert roles(ht) == ["tester", "coder", "reviewer"]
    got = ht.show(bead.id)
    assert got.loop == "merge-wait", ht.log()
    assert f"Tess wrote 1 test file(s) before any code: {TEST_FILE}" in got.notes
    saved = ht.project.store.bead_state(bead.id)
    assert saved["tests_by"] == "claude" and list(saved["tester_files"]) == [TEST_FILE]
    assert ht.events("tests_written")[0]["files"] == [TEST_FILE]
    # the tester got its own prompt and no handoff; the coder was shown the tests
    tester, coder = (c["argv"][1] for c in ht.engines.calls()[:2])
    assert "# Your role: tester" in tester and "You are Tess." in tester
    assert "No code for this bead exists yet." in tester
    assert "## Tests written before your work" in coder and f"- `{TEST_FILE}`" in coder
    assert "You may not change or delete these files" in coder
    # the tester session ran on the tester's route, with the tools to write files
    argv = ht.engines.calls()[0]["argv"]
    assert argv[argv.index("--tools") + 1] == "Bash,Read,Edit,Write,Glob,Grep"
    assert ht.sessions()[0]["agent"] == "Tess"


def test_a_coder_that_changes_the_testers_tests_cannot_hand_off(ht: Harness) -> None:
    bead = ht.bead()
    tamper = [
        {"commit": {"path": "hello.txt", "text": "hello\n", "message": "code"}},
        {"commit": {"path": TEST_FILE, "text": "def test_hello():\n    pass\n", "message": "x"}},
        {"run": HANDOFF},
    ]
    restore = [
        {"commit": {"path": TEST_FILE, "text": "def test_hello():\n    ...\n", "message": "back"}},
        {"run": HANDOFF},
    ]
    ht.engines.plan(
        {"match": {"role": "tester"}, "steps": WRITE_TESTS},
        {"match": {"role": "coder", "n": 1}, "steps": tamper},
        {"match": {"role": "coder", "n": 2}, "steps": restore},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    ht.run()
    # the first handoff was refused, so a second coder session was needed
    assert roles(ht) == ["tester", "coder", "coder", "reviewer"], ht.log()
    assert ht.show(bead.id).loop == "merge-wait"
    from forge import actions

    worktree = ht.project.cfg.coder_worktrees()[0]
    assert actions.changed_tester_files(ht.project, bead.id, worktree) == []


def test_the_guard_names_the_changed_files_and_how_to_restore_them(ht: Harness) -> None:
    from forge import actions

    bead = ht.bead()
    ht.engines.plan(
        {"match": {"role": "tester"}, "steps": WRITE_TESTS},
        {
            "match": {"role": "coder"},
            "steps": [
                {"commit": {"path": TEST_FILE, "text": "# gone\n", "message": "weaken"}},
            ],
        },
    )
    ht.run(max_sessions=2)
    worktree = ht.project.cfg.coder_worktrees()[0]
    assert actions.changed_tester_files(ht.project, bead.id, worktree) == [TEST_FILE]
    refused = actions.handoff(ht.project, bead.id, cwd=worktree)
    assert not refused.ok and refused.code == 2
    assert "may not be changed or deleted: tests/test_greeting.py" in refused.message
    assert "git checkout " in refused.message and "forge park" in refused.message


def test_a_tester_that_writes_nothing_twice_lets_the_coder_start(ht: Harness) -> None:
    bead = ht.bead()
    ht.engines.plan(
        {"match": {"role": "tester"}, "steps": [{"say": "I could not think of a test."}]},
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    ht.run()
    assert roles(ht) == ["tester", "tester", "coder", "reviewer"]
    assert ht.project.store.bead_state(bead.id)["tests_by"] == "none"
    coder = next(c for c in ht.engines.calls() if c["role"] == "coder")["argv"][1]
    assert "## Tests written before your work" not in coder


def test_the_tester_can_park_a_bead_it_cannot_write_tests_for(ht: Harness) -> None:
    bead = ht.bead()
    ht.engines.plan(
        {
            "match": {"role": "tester"},
            "steps": [{"run": ["forge", "park", "Criterion 1 names no output format.", "--open"]}],
        }
    )
    ht.run()
    got = ht.show(bead.id)
    assert roles(ht) == ["tester"] and got.loop == "parked"
    assert "Parked by Tess: Criterion 1 names no output format." in got.notes


def test_the_tester_is_told_what_the_human_answered(ht: Harness) -> None:
    # Found on a real run: the tester asked, the human answered, and the next
    # tester session asked the same question again, because nobody told it.
    from forge import actions

    bead = ht.bead()
    ask = ["forge", "park", "Colon or no colon?", "--option", "With a colon", "--option", "None"]
    ht.engines.plan(
        {"match": {"role": "tester", "n": 1}, "steps": [{"run": ask}]},
        {"match": {"role": "tester", "n": 2}, "steps": WRITE_TESTS},
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    ht.run()
    assert ht.show(bead.id).loop == "parked"
    assert questions.answer(ht.project, bead.id, 1, via="app").ok
    ht.run()
    second = [c for c in ht.engines.calls() if c["env"].get("FORGE_ROLE") == "tester"][1]
    brief = second["argv"][1]
    assert "> Asked: Colon or no colon?" in brief and "> Answer: With a colon" in brief
    assert "do not ask the same thing again" in brief
    assert ht.show(bead.id).loop == "merge-wait"
    assert actions.tier_of(ht.show(bead.id)) == "standard"


LADDER = (
    '[tests]\nfirst = "off"\ntester = []\n',
    '[tests]\nfirst = "off"\n[routing]\nladder = "haiku"\n',
)


def coder_models(h: Harness) -> list[str]:
    return [s["label"] for s in h.sessions() if s["role"] == "coder"]


def test_a_cheaper_model_gets_the_first_try_when_the_tests_came_first(
    repo: Path, engines: FakeEngines
) -> None:
    h = harness_with(repo, engines, "", replace=LADDER)
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "tester"}, "steps": WRITE_TESTS},
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run()
    assert h.show(bead.id).loop == "merge-wait", h.log()
    assert coder_models(h) == ["cc/claude-haiku-5-5"]
    assert h.project.store.bead_state(bead.id)["rung"] == "cheap"
    assert "ladder   " in h.log() and "first try on cc/claude-haiku-5-5" in h.log()
    # a trivial bead, and one whose tests were not written first, are not touched
    small = h.bead("Small", labels=["tier:trivial"])
    h.project.store.set_bead_state(small.id, coder_provider="")
    d = h.dispatcher()
    plain = d.router.choose("coder", "trivial")
    assert d.cheap_first(Job("code", "coder", small, "trivial"), plain) is plain
    untested = h.bead("No tests first")
    usual = d.router.choose("coder", "standard")
    assert d.cheap_first(Job("code", "coder", untested, "standard"), usual) is usual


def test_a_failed_first_round_moves_the_bead_to_the_tiers_own_coder(
    repo: Path, engines: FakeEngines
) -> None:
    h = harness_with(repo, engines, "", replace=LADDER)
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "tester"}, "steps": WRITE_TESTS},
        {"match": {"role": "coder", "n": 1}, "steps": code()},
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": code(text="hello, world\n")},
        {"match": {"role": "reviewer", "n": 2}, "steps": review_with()},
    )
    h.run()
    got = h.show(bead.id)
    assert got.loop == "merge-wait", h.log()
    # the cheap try, then the standard coder; the tier itself did not change
    assert coder_models(h) == ["cc/claude-haiku-5-5", "cc/claude-sonnet-5-5"]
    assert got.tier == "standard"
    assert h.project.store.bead_state(bead.id)["rung"] == "up"
    (moved,) = h.events("promotion")
    assert (moved["source"], moved["target"]) == ("standard, cheaper first try", "standard")
    assert "the standard tier's own coder takes over" in got.notes


def test_trivial_beads_and_work_under_way_get_no_tester(ht: Harness) -> None:
    trivial = ht.bead("Small", labels=["tier:trivial"])
    ht.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    ht.run()
    assert "tester" not in roles(ht) and ht.show(trivial.id).loop == "merge-wait"
    # a bead a coder has already worked on is not sent back for tests
    d = ht.dispatcher()
    started = ht.bead("Under way")
    ht.project.store.set_bead_state(started.id, coder_provider="claude")
    assert d.first_job(started, "standard").kind == "code"
    fresh = ht.bead("Fresh")
    assert d.first_job(fresh, "standard").kind == "test"


def test_the_coder_stays_off_the_provider_that_wrote_the_tests(ht: Harness) -> None:
    bead = ht.bead()
    d = ht.dispatcher()
    assert d.coded_on(Job("code", "coder", bead, "standard")) == ""
    ht.project.store.set_bead_state(bead.id, tests_by="codex", coder_provider="claude")
    assert d.coded_on(Job("code", "coder", bead, "standard")) == "codex"
    assert d.coded_on(Job("review", "reviewer", bead, "standard")) == "claude"
    ht.project.store.set_bead_state(bead.id, tests_by="none")
    assert d.coded_on(Job("code", "coder", bead, "standard")) == ""


def test_a_decision_by_the_human_unlocks_the_testers_tests(ht: Harness) -> None:
    """Seen on a real run: the tests expected one key, the spec named another,
    and the coder parked the bead. The answer goes to the coder, who must be
    able to bring the tests in line with it."""
    from forge import actions

    bead = ht.bead()
    ht.engines.plan(
        {"match": {"role": "tester"}, "steps": WRITE_TESTS},
        {
            "match": {"role": "coder", "n": 1},
            "steps": [
                {
                    "run": [
                        "forge",
                        "park",
                        "The test expects 'name'; the spec says 'course'.",
                        "--option",
                        "Use 'course' and change the test",
                        "--option",
                        "Use 'name' as the test says",
                    ]
                }
            ],
        },
        {
            "match": {"role": "coder", "n": 2},
            "steps": [
                {
                    "commit": {
                        "path": TEST_FILE,
                        "text": "def test_course():\n    ...\n",
                        "message": "t",
                    }
                },
                {"commit": {"path": "hello.txt", "text": "hello\n", "message": "code"}},
                {"run": HANDOFF},
            ],
        },
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    ht.run()
    assert ht.show(bead.id).loop == "parked"
    assert actions.decide(ht.project, bead.id, "Use 'course'.", outcome="fix").ok
    saved = ht.project.store.bead_state(bead.id)
    assert saved["tester_files"] == {} and saved["tests_unlocked"] == [TEST_FILE]
    ht.run()
    assert ht.show(bead.id).loop == "merge-wait", (
        ht.log()
    )  # the changed test did not stop the handoff
    prompt = [c for c in ht.engines.calls() if c["role"] == "coder"][1]["argv"][1]
    assert "that decision comes first" in prompt and f"`{TEST_FILE}`" in prompt
    assert roles(ht).count("tester") == 1  # the tester is not run again
