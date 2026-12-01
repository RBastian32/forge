"""describe(): the new "real reason" rule also rewrites errors that are not git's.

`_reason` returns the first line that starts with `fatal:` or `error:` from
any error detail. For a timeout or a failed setup command the detail is
"<what happened>\n<the command's output>", so one line of the program's
output replaces the sentence that says what happened. Before the change both
read "Tests first could not be checked: The tests timed out." / "... The setup
command failed in the base checkout."
"""

from __future__ import annotations

from pathlib import Path

from forge.testsfirst import describe, prove

from conftest import commit_file, git

PATTERNS = ["test_*.py"]


def _branch_with_a_test(repo: Path) -> str:
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "work")
    commit_file(repo, "test_app.py", "import app\n", "test")
    return base


def test_a_timeout_is_still_called_a_timeout(repo: Path, tmp_path: Path) -> None:
    base = _branch_with_a_test(repo)
    proof = prove(
        repo,
        base,
        patterns=PATTERNS,
        # prints a line a build tool would print, then hangs
        command="sh -c 'echo \"error: warming up the cache\"; sleep 30' {files}",
        timeout=1,
        scratch=tmp_path / "scratch",
    )
    assert proof.status == "error" and proof.detail.startswith("The tests timed out.")
    assert "timed out" in describe(proof), describe(proof)


def test_a_failed_setup_command_is_still_called_that(repo: Path, tmp_path: Path) -> None:
    base = _branch_with_a_test(repo)

    proof = prove(
        repo,
        base,
        patterns=PATTERNS,
        command="python3 {files}",
        timeout=30,
        scratch=tmp_path / "scratch",
        setup="echo 'error: No solution found when resolving dependencies' >&2; exit 2",
    )
    assert proof.status == "error"
    assert "setup command failed" in describe(proof), describe(proof)
