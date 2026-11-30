"""A finding blocks when a test proves it: forge runs the reviewer's test."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_dispatcher import HANDOFF, Harness, finding, harness_with, review_plan, review_with, rule

from forge import repro
from forge.beads import LABEL_FOLLOW_UP
from forge.config import Config

from conftest import FakeEngines

# The "tests" here are shell scripts: exit 0 passes, exit 1 fails, 2 cannot run.
PROOF = (
    '[review]\nrequire_repro = "off"\npromote_after = 1\n',
    '[review]\nrepro_command = "sh {file}"\n',
)
# Passes while hello.txt does not hold the bare word "hello": true on the base
# (no such file), false after the coder's first commit, true again after the fix.
REGRESSION = "if grep -qx hello hello.txt 2>/dev/null; then exit 1; fi\n"
ALWAYS_FAILS = "exit 1\n"  # fails on the base too: not caused by the change
NEW_BEHAVIOUR = "test -f hello.txt || exit 2\ngrep -q world hello.txt || exit 1\n"
PASSES = "exit 0\n"


@pytest.fixture
def hp(repo: Path, engines: FakeEngines) -> Harness:
    return harness_with(repo, engines, "", replace=PROOF)


def reviewer_with_test(script: str, **kw: object) -> list[dict]:
    write = {"run": ["sh", "-c", f"printf '%s' '{script}' > check.sh"]}
    return [write, *review_with(finding(repro_file="check.sh", **kw))]


FIX = [
    {"commit": {"path": "hello.txt", "text": "hello, world\n", "message": "fix"}},
    {"run": HANDOFF},
]


def test_paths_that_leave_the_worktree_are_refused(tmp_path: Path) -> None:
    (tmp_path / "t.sh").write_text(PASSES)
    assert repro.safe_path(tmp_path, "t.sh") == tmp_path / "t.sh"
    for bad in ("", "/etc/passwd", "../x.sh", "a/../../x.sh", "~/x.sh"):
        assert repro.safe_path(tmp_path, bad) is None


def test_a_test_file_is_run_and_its_result_named(hp: Harness, tmp_path: Path) -> None:
    cfg: Config = hp.project.cfg
    for name, body, state in (
        ("a.sh", PASSES, "passes"),
        ("b.sh", ALWAYS_FAILS, "fails"),
        ("c.sh", "exit 2\n", "broken"),  # a collection error proves nothing
    ):
        (tmp_path / name).write_text(body)
        assert repro.run_test(cfg, tmp_path, name) == state
    assert repro.run_test(cfg, tmp_path, "nothing.sh") == "missing"


def test_a_regression_proved_by_a_test_blocks_without_a_judge(hp: Harness) -> None:
    bead = hp.bead()
    review_plan(
        hp,
        {"match": {"role": "reviewer", "n": 1}, "steps": reviewer_with_test(REGRESSION)},
        {"match": {"role": "coder", "n": 2}, "steps": FIX},
    )
    hp.run()
    got = hp.show(bead.id)
    # no judge was asked, and round 2 needed no reviewer: the kept test passed
    assert [s["role"] for s in hp.sessions()] == ["coder", "reviewer", "coder"]
    assert (got.loop, got.round) == ("merge-wait", 2), hp.log()
    assert "Returned to Ralph after review round 1. 1 blocking findings: r1-1" in got.notes
    assert "test(s) that proved the findings of round 1 now pass (no reviewer session)" in got.notes
    (event,) = hp.events("repro")
    assert (event["here"], event["base"], event["ruling"]) == ("fails", "passes", "blocks")
    assert hp.events("repro_round")[0]["failing"] == 0
    # the coder was given the test itself, and told forge runs its own copy
    fix = [c for c in hp.engines.calls() if c["role"] == "coder"][1]["argv"][1]
    assert "## The tests that prove these findings" in fix
    assert "### `check.sh` (proves r1-1)" in fix and "grep -qx hello hello.txt" in fix
    assert (
        "Proof: forge ran the reviewer's test: it fails on this change; it passes on the base"
        in fix
    )
    assert "Ruling (blocks): Proved by a test that passes on the base" in fix
    # the review worktree was left clean on the reviewed commit
    assert not (hp.project.cfg.reviewer_worktree() / "check.sh").exists()


def test_a_fix_that_leaves_the_test_failing_comes_back_again(hp: Harness) -> None:
    bead = hp.bead()
    not_a_fix = [
        {"commit": {"path": "other.txt", "text": "x\n", "message": "not the fix"}},
        {"run": HANDOFF},
    ]
    review_plan(
        hp,
        {"match": {"role": "reviewer", "n": 1}, "steps": reviewer_with_test(REGRESSION)},
        {"match": {"role": "coder", "n": 2}, "steps": not_a_fix},
        {"match": {"role": "coder", "n": 3}, "steps": FIX},
    )
    hp.run()
    got = hp.show(bead.id)
    assert [s["role"] for s in hp.sessions()] == ["coder", "reviewer", "coder", "coder"]
    assert (got.loop, got.round) == ("merge-wait", 3), hp.log()
    assert [e["failing"] for e in hp.events("repro_round")] == [1, 0]
    # one confirmed finding is a narrow fix for the same model; the second
    # failed round moves the bead up a tier
    models = [
        c["argv"][c["argv"].index("--model") + 1]
        for c in hp.engines.calls()
        if c["role"] == "coder"
    ]
    assert models == ["claude-sonnet-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
    assert got.tier == "hard"
    third = [c for c in hp.engines.calls() if c["role"] == "coder"][2]["argv"][1]
    assert "Not fixed: the test that proved r1-1 still fails." in third


def test_a_proving_test_that_cannot_run_on_the_fix_goes_to_a_reviewer(hp: Harness) -> None:
    # Found on a real C++ run: a reviewer's test built only while the defect was
    # there. No fix could make it pass, and the bead went round in circles.
    bead = hp.bead()
    # fails (exit 1) while hello.txt holds the bare word, cannot run (exit 2) once it is fixed
    brittle = (
        "grep -qx hello hello.txt 2>/dev/null && exit 1; "
        "grep -q world hello.txt 2>/dev/null && exit 2; exit 0\n"
    )
    review_plan(
        hp,
        {"match": {"role": "reviewer", "n": 1}, "steps": reviewer_with_test(brittle)},
        {"match": {"role": "coder", "n": 2}, "steps": FIX},
        {"match": {"role": "reviewer", "n": 2}, "steps": review_with()},
    )
    hp.run()
    got = hp.show(bead.id)
    assert [s["role"] for s in hp.sessions()] == ["coder", "reviewer", "coder", "reviewer"]
    assert (got.loop, got.round) == ("merge-wait", 2), hp.log()
    assert hp.events("repro_round")[0]["unusable"] == 1
    second = [c for c in hp.engines.calls() if c["role"] == "reviewer"][1]["argv"][1]
    assert "forge could not run the test(s) that proved r1-1 on this commit" in second


def test_the_coder_cannot_pass_by_changing_the_test(hp: Harness) -> None:
    bead = hp.bead()
    tamper = [
        {"commit": {"path": "check.sh", "text": "exit 0\n", "message": "make the test pass"}},
        {"run": HANDOFF},
    ]
    review_plan(
        hp,
        {"match": {"role": "reviewer", "n": 1}, "steps": reviewer_with_test(REGRESSION)},
        {"match": {"role": "coder", "n": 2}, "steps": tamper},
        {"match": {"role": "coder", "n": 3}, "steps": FIX},
    )
    hp.run()
    # forge ran its own copy of the test, so the edited one did not count
    assert [e["failing"] for e in hp.events("repro_round")] == [1, 0]
    assert hp.show(bead.id).round == 3


def test_a_test_that_passes_proves_nothing_and_the_finding_is_listed(hp: Harness) -> None:
    bead = hp.bead()
    review_plan(hp, {"match": {"role": "reviewer"}, "steps": reviewer_with_test(PASSES)})
    hp.run()
    got = hp.show(bead.id)
    assert [s["role"] for s in hp.sessions()] == ["coder", "reviewer"]
    assert (got.loop, got.round) == ("merge-wait", 1), hp.log()
    (found,) = hp.events("finding")
    assert found["proposed"] is True  # as reported; the test then took it down
    assert hp.events("repro")[0]["here"] == "passes"
    assert (
        "its test does not prove it (it passes)"
        in hp.project.store.bead_dir(bead.id).joinpath("findings-r1.json").read_text()
    )


def test_a_blocker_with_no_test_is_listed_unless_no_test_can_show_it(hp: Harness) -> None:
    plain = hp.bead("No test given")
    review_plan(hp, {"match": {"role": "reviewer"}, "steps": review_with(finding())})
    hp.run()
    assert hp.show(plain.id).loop == "merge-wait"
    assert [s["role"] for s in hp.sessions()] == ["coder", "reviewer"]  # no judge


def test_an_untestable_finding_still_goes_to_the_judge(hp: Harness) -> None:
    bead = hp.bead()
    race = finding(evidence="UNTESTABLE: a race between two writers; read of the code")
    review_plan(
        hp,
        {"match": {"role": "reviewer"}, "steps": review_with(race)},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "not_blocking"))},
    )
    hp.run()
    assert [s["role"] for s in hp.sessions()] == ["coder", "reviewer", "judge"]
    assert hp.show(bead.id).loop == "merge-wait"


def test_a_defect_that_was_there_before_becomes_a_follow_up(hp: Harness) -> None:
    bead = hp.bead()
    review_plan(hp, {"match": {"role": "reviewer"}, "steps": reviewer_with_test(ALWAYS_FAILS)})
    hp.run()
    got = hp.show(bead.id)
    assert [s["role"] for s in hp.sessions()] == ["coder", "reviewer"]
    assert got.loop == "merge-wait", hp.log()
    (event,) = hp.events("repro")
    assert (event["base"], event["ruling"]) == ("fails", "follow_up")
    filed = hp.project.tracker.list(labels=[LABEL_FOLLOW_UP])
    assert [b.title for b in filed] == ["Greets the wrong planet"]


def test_a_test_of_new_behaviour_goes_to_the_judge_with_the_proof(hp: Harness) -> None:
    bead = hp.bead()
    review_plan(
        hp,
        {"match": {"role": "reviewer", "n": 1}, "steps": reviewer_with_test(NEW_BEHAVIOUR)},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": FIX},
    )
    hp.run()
    # the judge was asked once; round 2 was settled by the kept test
    assert [s["role"] for s in hp.sessions()] == ["coder", "reviewer", "judge", "coder"]
    assert hp.show(bead.id).round == 2
    judge = next(c for c in hp.engines.calls() if c["role"] == "judge")["argv"][1]
    assert "it cannot run on the base (it tests new behaviour)" in judge
    assert hp.events("repro")[0]["base"] == "broken"


def test_warn_records_the_proof_and_changes_nothing(repo: Path, engines: FakeEngines) -> None:
    warn = (PROOF[0], '[review]\nrequire_repro = "warn"\nrepro_command = "sh {file}"\n')
    h = harness_with(repo, engines, "", replace=warn)
    bead = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer"}, "steps": reviewer_with_test(PASSES)},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "not_blocking"))},
    )
    h.run()
    assert [s["role"] for s in h.sessions()] == ["coder", "reviewer", "judge"]
    assert h.events("repro")[0]["here"] == "passes" and h.show(bead.id).loop == "merge-wait"


def test_the_reviewer_is_told_a_file_name_no_earlier_bead_used(hp: Harness) -> None:
    bead = hp.bead()
    review_plan(hp, {"match": {"role": "reviewer"}, "steps": review_with()})
    hp.run()
    prompt = next(c for c in hp.engines.calls() if c["role"] == "reviewer")["argv"][1]
    stem = bead.id.replace("-", "_").replace(".", "_")
    assert f"`test_review_{stem}_r1_<n>.py`" in prompt and "It must be a new file" in prompt


def test_the_proving_tests_name_follows_the_projects_template(
    repo: Path, engines: FakeEngines
) -> None:
    # A C++ project keeps its tests elsewhere and under another ending.
    named = (PROOF[0], PROOF[1] + 'repro_name = "test/host/review_{bead}_r{round}_{n}.cpp"\n')
    h = harness_with(repo, engines, "", replace=named)
    h.bead()
    review_plan(h, {"match": {"role": "reviewer"}, "steps": review_with()})
    h.run()
    brief = next(c for c in h.engines.calls() if c["role"] == "reviewer")["argv"][1]
    assert "Name a proving test `test/host/review_tst_001_r1_<n>.cpp`" in brief
    assert "at that path" in brief


def test_a_test_written_over_an_existing_file_is_not_a_proof(hp: Harness) -> None:
    # seen on a real run: the reviewer reused the name of an earlier bead's proving test
    bead = hp.bead()
    overwrite = [
        {"run": ["sh", "-c", "printf 'exit 1\n' > hello.txt"]},  # a file the coder committed
        *review_with(finding(repro_file="hello.txt")),
    ]
    review_plan(hp, {"match": {"role": "reviewer"}, "steps": overwrite})
    hp.run()
    assert hp.events("repro")[0]["here"] == "missing"
    text = hp.project.store.bead_dir(bead.id).joinpath("findings-r1.json").read_text()
    assert "it replaces a file that was already in the repository" in text
    assert hp.show(bead.id).loop == "merge-wait"  # listed, not blocking
