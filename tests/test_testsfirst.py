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
