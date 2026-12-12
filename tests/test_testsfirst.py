from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from forge.gate import GateResult, run_gate
from forge.testsfirst import Proof, describe, new_test_files, prove

from conftest import commit_file, git

PATTERNS = ["test_*.py", "*_test.py", "tests/*"]
COMMAND = 'python3 -c "import sys; sys.exit(0)" {files}'


def branch(repo: Path) -> str:
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "work")
    return base


def worktree_count(repo: Path) -> int:
    return len(git(repo, "worktree", "list").splitlines())


# A test "fails" when the module it imports is missing a function.
TEST_BODY = "import app\nassert app.double(2) == 4\n"
CHECK = "python3 {files}"


def prove_it(repo: Path, base: str, tmp_path: Path, **kw: Any) -> Proof:
    kw.setdefault("command", CHECK)
    return prove(repo, base, patterns=PATTERNS, timeout=60, scratch=tmp_path / "scratch", **kw)


def test_new_files_match_patterns_at_any_depth(repo: Path) -> None:
    base = branch(repo)
    commit_file(repo, "a/b/test_x.py", "")
    commit_file(repo, "pkg/tests/data/helper.txt", "")
    commit_file(repo, "pkg/y_test.py", "")
    commit_file(repo, "src/app.py", "")
    assert new_test_files(repo, base, "HEAD", PATTERNS) == [
        "a/b/test_x.py",
        "pkg/tests/data/helper.txt",
        "pkg/y_test.py",
    ]


def test_deleted_test_files_are_excluded(repo: Path) -> None:
    commit_file(repo, "test_old.py", "x\n", "old")
    base = branch(repo)
    git(repo, "rm", "-q", "test_old.py")
    git(repo, "commit", "-q", "-m", "rm")
    assert new_test_files(repo, base, "HEAD", PATTERNS) == []


def test_a_new_test_that_fails_on_the_base_is_proved(repo: Path, tmp_path: Path) -> None:
    base = branch(repo)
    commit_file(repo, "app.py", "def double(x):\n    return x * 2\n", "feature")
    commit_file(repo, "test_app.py", TEST_BODY, "test")
    proof = prove_it(repo, base, tmp_path)
    assert proof.status == "proved"
    assert proof.tests == ["test_app.py"]
    assert "ModuleNotFoundError" in proof.detail
    assert worktree_count(repo) == 1


def test_a_new_test_that_passes_on_the_base_is_not_proved(repo: Path, tmp_path: Path) -> None:
    base = branch(repo)
    commit_file(repo, "test_app.py", "assert 1 + 1 == 2\n")
    proof = prove_it(repo, base, tmp_path)
    assert proof.status == "not-proved"
    assert "do not test the change" in describe(proof)
    assert worktree_count(repo) == 1


def test_a_diff_without_tests_is_no_tests(repo: Path, tmp_path: Path) -> None:
    base = branch(repo)
    commit_file(repo, "app.py", "x = 1\n")
    proof = prove_it(repo, base, tmp_path)
    assert proof.status == "no-tests"
    assert worktree_count(repo) == 1
    assert not (tmp_path / "scratch").exists() or not list((tmp_path / "scratch").iterdir())


def test_a_modified_existing_test_is_checked_with_the_branch_version(
    repo: Path, tmp_path: Path
) -> None:
    commit_file(repo, "tests/test_it.py", "assert True\n", "old test")
    base = branch(repo)
    commit_file(repo, "tests/test_it.py", "import nothing_like_this\n", "stricter")
    proof = prove_it(repo, base, tmp_path)
    assert proof.status == "proved"
    assert proof.tests == ["tests/test_it.py"]


def test_files_with_spaces_are_quoted(repo: Path, tmp_path: Path) -> None:
    base = branch(repo)
    commit_file(repo, "tests/my test.py", "raise SystemExit(1)\n")
    commit_file(repo, "tests/other.py", "raise SystemExit(1)\n")
    seen: list[str] = []

    def runner(cmd: str, cwd: Path, *, timeout: int) -> GateResult:
        seen.append(cmd)
        return run_gate(cmd, cwd, timeout=timeout)

    proof = prove_it(repo, base, tmp_path, runner=runner, command="python3 -m py_compile {files}")
    assert "'tests/my test.py'" in seen[0]
    assert proof.tests == ["tests/my test.py", "tests/other.py"]
    assert proof.status == "not-proved"  # compiles fine, so it exits 0


def test_the_worktree_is_gone_when_the_runner_raises(repo: Path, tmp_path: Path) -> None:
    base = branch(repo)
    commit_file(repo, "test_app.py", "x\n")
    seen: list[Path] = []

    def boom(cmd: str, cwd: Path, *, timeout: int) -> GateResult:
        seen.append(cwd)
        assert cwd.exists()
        raise RuntimeError("runner exploded")

    proof = prove_it(repo, base, tmp_path, runner=boom)
    assert proof.status == "error"
    assert "runner exploded" in proof.detail
    assert not seen[0].exists()
    assert worktree_count(repo) == 1


def test_a_timeout_is_an_error(repo: Path, tmp_path: Path) -> None:
    base = branch(repo)
    commit_file(repo, "test_app.py", "x\n")

    def slow(cmd: str, cwd: Path, *, timeout: int) -> GateResult:
        return GateResult(False, 124, 5.0, "still going", cmd)

    proof = prove_it(repo, base, tmp_path, runner=slow)
    assert proof.status == "error"
    assert "timed out" in proof.detail
    assert worktree_count(repo) == 1


def test_the_detail_is_cut(repo: Path, tmp_path: Path) -> None:
    base = branch(repo)
    commit_file(repo, "test_app.py", "x\n")

    def noisy(cmd: str, cwd: Path, *, timeout: int) -> GateResult:
        return GateResult(False, 1, 0.1, "x" * 5000, cmd)

    assert len(prove_it(repo, base, tmp_path, runner=noisy).detail) <= 1500


def test_a_bad_base_is_an_error(repo: Path, tmp_path: Path) -> None:
    proof = prove_it(repo, "no-such-ref", tmp_path)
    assert proof.status == "error"


@pytest.mark.parametrize(
    ("status", "words"),
    [("proved", "fail on the base"), ("no-tests", "no test files"), ("error", "could not")],
)
def test_describe_is_plain(status: str, words: str) -> None:
    assert words in describe(Proof(status, ["test_a.py"], "boom"))


def test_a_test_file_that_was_only_moved_is_not_a_new_test(repo: Path, tmp_path: Path) -> None:
    commit_file(repo, "tests/test_old.py", "assert True\n" * 12, "an existing test")
    base = branch(repo)
    git(repo, "mv", "tests/test_old.py", "tests/test_new.py")
    git(repo, "commit", "-q", "-m", "move")
    assert new_test_files(repo, base, "HEAD", PATTERNS) == []
    assert prove_it(repo, base, tmp_path).status == "no-tests"
    # moved and changed: the new path holds new content
    (repo / "tests" / "test_new.py").write_text("assert True\n" * 11 + "assert 1 + 1 == 2\n")
    git(repo, "commit", "-q", "-am", "extend")
    assert new_test_files(repo, base, "HEAD", PATTERNS) == ["tests/test_new.py"]


def test_a_scratch_folder_that_cannot_be_made_is_an_error_not_a_crash(
    repo: Path, tmp_path: Path
) -> None:
    base = branch(repo)
    commit_file(repo, "test_app.py", TEST_BODY, "test")
    blocker = tmp_path / "file-in-the-way"
    blocker.write_text("")
    proof = prove(
        repo, base, patterns=PATTERNS, command=CHECK, timeout=60, scratch=blocker / "scratch"
    )
    assert proof.status == "error" and "could not be run" in proof.detail
    assert worktree_count(repo) == 1


def test_the_setup_command_runs_in_the_base_checkout_first(repo: Path, tmp_path: Path) -> None:
    """Without the environment a test fails for the wrong reason and would
    count as proof. Here setup provides what the test needs to pass."""
    base = branch(repo)
    commit_file(repo, "test_env.py", "import generated\n", "test")
    plain = prove_it(repo, base, tmp_path)
    assert plain.status == "proved"  # fails only because nothing was set up
    ready = prove_it(repo, base, tmp_path, setup="touch generated.py")
    assert ready.status == "not-proved"
    broken = prove_it(repo, base, tmp_path, setup="echo no network >&2; exit 3")
    assert broken.status == "error" and "setup command failed" in broken.detail
    assert "no network" in broken.detail and worktree_count(repo) == 1


# ---- the proof inside a session's sandbox ---------------------------------------
#
# A session may not create folders in the project's .git (seen on a real run:
# 39 of 39 saved errors were "could not create directory of
# '.git/worktrees/tests-first-...': Operation not permitted"). The base checkout
# must therefore be made without writing there.


def _session_checkout(repo: Path, tmp_path: Path) -> tuple[Path, str]:
    """A linked worktree with a feature and its test, as a coder's session has."""
    base = git(repo, "rev-parse", "HEAD")
    tree = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "work", str(tree), base)
    commit_file(tree, "app.py", "def double(x):\n    return x * 2\n", "feature")
    commit_file(tree, "test_app.py", TEST_BODY, "test")
    return tree, base


def test_the_proof_needs_no_write_into_the_git_folder(repo: Path, tmp_path: Path) -> None:
    import os

    tree, base = _session_checkout(repo, tmp_path)
    locked = [repo / ".git" / "worktrees", repo / ".git"]
    for folder in locked:
        os.chmod(folder, 0o555)
    try:
        proof = prove_it(tree, base, tmp_path)
    finally:
        for folder in reversed(locked):
            os.chmod(folder, 0o755)
    assert proof.status == "proved", proof.detail
    assert "ModuleNotFoundError" in proof.detail


def test_the_tests_run_in_a_real_repository_at_the_base_commit(repo: Path, tmp_path: Path) -> None:
    tree, base = _session_checkout(repo, tmp_path)
    proof = prove_it(tree, base, tmp_path, command="sh -c 'git rev-parse HEAD; exit 1' {files}")
    assert proof.status == "proved"
    assert base in proof.detail


def test_nothing_is_left_behind_after_a_proof(repo: Path, tmp_path: Path) -> None:
    tree, base = _session_checkout(repo, tmp_path)
    before = worktree_count(repo)
    assert prove_it(tree, base, tmp_path).status == "proved"
    assert worktree_count(repo) == before
    assert not list((tmp_path / "scratch").iterdir())
    assert not (repo / ".git" / "objects" / "info" / "alternates").exists()


def test_an_error_names_the_real_reason_not_gits_first_line() -> None:
    detail = (
        "git failed: Preparing worktree (detached HEAD b8a95cb)\n"
        "fatal: could not create directory of '/p/.git/worktrees/x': Operation not permitted"
    )
    text = describe(Proof("error", ["test_a.py"], detail))
    assert "could not create directory" in text and "Operation not permitted" in text


def test_overlapping_proofs_preserve_each_others_checkout(repo, tmp_path):
    base = branch(repo)
    commit_file(repo, "test_app.py", "assert False\n")
    results = []

    def overlap(command, cwd, **kw):
        results.append(prove_it(repo, base, tmp_path).status)
        results.append((cwd / "test_app.py").exists())
        return run_gate(command, cwd, **kw)

    proof = prove_it(repo, base, tmp_path, runner=overlap)
    assert results == ["proved", True]
    assert proof.status == "proved"
