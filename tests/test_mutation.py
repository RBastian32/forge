"""Mutation testing: choosing files, reading mutmut's output, making findings.

The sample outputs below were written from knowledge of mutmut, not captured
from a real run.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from forge import mutation
from forge.config import Config
from forge.gate import GateResult
from forge.mutation import MutationResult, as_findings, parse_survivors, run, target_files

from conftest import commit_file, git, write_script

PATTERNS = ("test_*.py", "*_test.py", "tests/*", "test/*")

OLD_OUTPUT = """\
To apply a mutant on disk:
    mutmut apply <id>

To show a mutant:
    mutmut show <id>


Timed out ⏰ (2)

---- src/slow.py (2) ----

9, 10

Suspicious 🤔 (1)

---- src/odd.py (1) ----

11

Survived 🙁 (5)

---- src/slug.py (3) ----

1-3

---- src/feed.py (2) ----

7, 12
"""

NEW_OUTPUT = """\
    slug.x_make_slug__mutmut_1: survived
    slug.x_make_slug__mutmut_2: killed
    slug.x_make_slug__mutmut_3: timeout
    pkg.feed.xǁFeedǁparse__mutmut_4: survived
    pkg.feed.x_other__mutmut_5: suspicious
    pkg.feed.x_other__mutmut_6: no tests
    ghost.mod.x_f__mutmut_7: survived
"""


def test_the_older_format_lists_survivors_per_file_and_ignores_the_rest() -> None:
    assert parse_survivors(OLD_OUTPUT) == [
        {"id": "1", "file": "src/slug.py", "line": 0},
        {"id": "2", "file": "src/slug.py", "line": 0},
        {"id": "3", "file": "src/slug.py", "line": 0},
        {"id": "7", "file": "src/feed.py", "line": 0},
        {"id": "12", "file": "src/feed.py", "line": 0},
    ]


def test_the_newer_format_keeps_only_survived_and_maps_modules_to_files(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "feed.py").write_text("")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "slug.py").write_text("")
    found = parse_survivors(NEW_OUTPUT, cwd=tmp_path)
    assert found == [
        {"id": "slug.x_make_slug__mutmut_1", "file": "src/slug.py", "line": 0},
        {"id": "pkg.feed.xǁFeedǁparse__mutmut_4", "file": "pkg/feed.py", "line": 0},
        {"id": "ghost.mod.x_f__mutmut_7", "file": "ghost.mod", "line": 0},
    ]


def test_without_a_directory_the_module_name_is_kept() -> None:
    assert [s["file"] for s in parse_survivors(NEW_OUTPUT)] == ["slug", "pkg.feed", "ghost.mod"]


@pytest.mark.parametrize(
    "text",
    ["", "nothing here", "Survived 🙁 (0)\n", "Survived\n---- a.py (1) ----\nnot ids\n"],
)
def test_unparseable_output_gives_no_survivors(text: str) -> None:
    assert parse_survivors(text) == []


def test_ids_outside_a_survived_section_are_ignored() -> None:
    text = (
        "Killed 🎉 (1)\n\n---- a.py (1) ----\n\n4\n\nSurvived 🙁 (1)\n\n---- b.py (1) ----\n\n5\n"
    )
    assert parse_survivors(text) == [{"id": "5", "file": "b.py", "line": 0}]


def branch_repo(repo: Path) -> str:
    commit_file(repo, "src/slug.py", "def slug(t):\n    return t\n")
    commit_file(repo, "src/old.py", "x = 1\n")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "feat")
    commit_file(repo, "src/slug.py", "def slug(t):\n    return t.lower()\n")
    commit_file(repo, "src/new part.py", "y = 2\n")
    commit_file(repo, "tests/test_slug.py", "def test_a():\n    pass\n")
    commit_file(repo, "pkg/checks_test.py", "def test_b():\n    pass\n")
    commit_file(repo, "docs/readme.md", "hi\n")
    (repo / "src" / "old.py").unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "drop old")
    return base


def test_target_files_are_changed_source_files_that_still_exist(repo: Path) -> None:
    base = branch_repo(repo)
    assert target_files(repo, base, "HEAD", PATTERNS) == ["src/new part.py", "src/slug.py"]
    assert target_files(repo, base, "HEAD", PATTERNS, suffixes=(".md",)) == ["docs/readme.md"]


def test_target_files_of_an_unknown_ref_are_empty(repo: Path) -> None:
    assert target_files(repo, "main", "nope", PATTERNS) == []


FAKE_MUTMUT = """\
import sys
log = LOGPATH
open(log, "a").write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1] == "run":
    print("running mutants")
    sys.exit(2)
if sys.argv[1] == "results":
    print("Survived 🙁 (2)\\n\\n---- src/slug.py (2) ----\\n\\n1, 4\\n")
    sys.exit(0)
sys.exit(1)
"""


def install_mutmut(fake_bin: Path, log: Path) -> None:
    write_script(fake_bin / "mutmut", FAKE_MUTMUT.replace("LOGPATH", repr(str(log))))


def test_run_mutates_the_changed_files_and_reports_survivors(
    repo: Path, fake_bin: Path, tmp_path: Path
) -> None:
    base = branch_repo(repo)
    log = tmp_path / "mutmut.log"
    install_mutmut(fake_bin, log)
    result = run(
        repo,
        base,
        command="mutmut run --paths-to-mutate {files}",
        results="mutmut results",
        timeout=60,
        test_patterns=PATTERNS,
    )
    assert result.status == "ok", result.detail
    assert [s["id"] for s in result.survivors] == ["1", "4"]
    assert result.detail == "2 surviving mutants in 2 file(s)"
    calls = log.read_text().splitlines()
    assert calls[0] == "run --paths-to-mutate src/new part.py,src/slug.py"
    assert calls[1] == "results"


def test_a_tool_that_is_not_installed_is_skipped(repo: Path) -> None:
    base = branch_repo(repo)
    result = run(
        repo,
        base,
        command="forge-no-such-mutation-tool {files}",
        results="forge-no-such-mutation-tool results",
        timeout=60,
        test_patterns=PATTERNS,
    )
    assert result.status == "skipped"
    assert "not installed" in result.detail


def test_a_python_module_that_is_missing_is_skipped(repo: Path) -> None:
    base = branch_repo(repo)
    result = run(
        repo,
        base,
        command="echo 'No module named mutmut' >&2; exit 1",
        results="true",
        timeout=60,
        test_patterns=PATTERNS,
    )
    assert result.status == "skipped"


def test_no_target_files_is_skipped_without_running_anything(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    calls: list[str] = []

    def runner(command: str, cwd: Path, *, timeout: int) -> GateResult:
        calls.append(command)
        raise AssertionError("must not run")

    result = run(
        repo,
        base,
        command="mutmut run {files}",
        results="mutmut results",
        timeout=5,
        test_patterns=PATTERNS,
        runner=runner,
    )
    assert result == MutationResult("skipped", [], "no changed source files to mutate")
    assert calls == []


def test_only_test_files_changed_is_skipped(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    commit_file(repo, "tests/test_x.py", "def test_a():\n    pass\n")
    result = run(
        repo,
        base,
        command="false {files}",
        results="false",
        timeout=5,
        test_patterns=PATTERNS,
    )
    assert result.status == "skipped"


def fake_runner(*codes_and_tails: tuple[int, str]):  # type: ignore[no-untyped-def]
    queue = list(codes_and_tails)
    seen: list[str] = []

    def runner(command: str, cwd: Path, *, timeout: int) -> GateResult:
        seen.append(command)
        code, tail = queue.pop(0)
        return GateResult(code == 0, code, 1.5, tail, command)

    runner.seen = seen  # type: ignore[attr-defined]
    return runner


def test_a_timeout_is_an_error(repo: Path) -> None:
    base = branch_repo(repo)
    result = run(
        repo,
        base,
        command="mutmut run {files}",
        results="mutmut results",
        timeout=7,
        test_patterns=PATTERNS,
        runner=fake_runner((124, "")),
    )
    assert result.status == "error" and "timed out after 7s" in result.detail


def test_a_crash_without_results_is_an_error_and_a_clean_run_is_ok(repo: Path) -> None:
    base = branch_repo(repo)
    kwargs = dict(
        command="mutmut run {files}", results="mutmut results", timeout=7, test_patterns=PATTERNS
    )
    crashed = run(
        repo, base, **kwargs, runner=fake_runner((1, "Traceback (most recent call last)"), (0, ""))
    )
    assert crashed.status == "error" and "Traceback" in crashed.detail
    clean = run(repo, base, **kwargs, runner=fake_runner((0, "all killed"), (0, "")))
    assert clean.status == "ok" and clean.survivors == []
    assert clean.seconds == 3.0


def test_results_are_read_from_the_runner_tail_when_no_file_is_written(repo: Path) -> None:
    base = branch_repo(repo)
    result = run(
        repo,
        base,
        command="mutmut run {files}",
        results="mutmut results",
        timeout=7,
        test_patterns=PATTERNS,
        runner=fake_runner((2, "survived"), (0, "Survived 🙁 (1)\n---- a.py (1) ----\n3\n")),
    )
    assert result.survivors == [{"id": "3", "file": "a.py", "line": 0}]


def test_applies_needs_the_switch_and_a_listed_tier(cfg: Config) -> None:
    assert not mutation.applies(cfg, "hard")
    on = dataclasses.replace(cfg, mutation=dataclasses.replace(cfg.mutation, enabled=True))
    assert mutation.applies(on, "hard")
    assert not mutation.applies(on, "standard")


def survivors(n: int) -> list[dict[str, object]]:
    return [
        {"id": str(i), "file": f"src/m{i}.py", "line": i if i % 2 else 0} for i in range(1, n + 1)
    ]


def test_findings_are_p1_and_continue_the_numbering() -> None:
    found = as_findings(survivors(2), round_no=2, start=4, max_findings=10)
    assert [f.id for f in found] == ["r2-4", "r2-5"]
    first = found[0]
    assert first.title == "A mutant survives in src/m1.py:1"
    assert found[1].title == "A mutant survives in src/m2.py"
    assert (first.severity, first.reported_severity, first.kind, first.round) == (
        "P1",
        "P1",
        "new",
        2,
    )
    assert first.spec == "The bead's tests must fail when the code is wrong."
    assert "mutmut show 1" in first.evidence
    assert "still pass when this code is changed" in first.problem
    assert not first.blocks and not first.proposed


def test_findings_are_cut_with_a_summary_of_the_rest() -> None:
    found = as_findings(survivors(8), round_no=1, start=1, max_findings=4)
    assert len(found) == 4
    assert [f.id for f in found] == ["r1-1", "r1-2", "r1-3", "r1-4"]
    assert found[-1].title == "and 5 more mutants survive"
    assert found[2].title.startswith("A mutant survives in src/m3.py")


def test_findings_at_the_limit_are_not_cut_and_zero_gives_none() -> None:
    assert len(as_findings(survivors(4), round_no=1, start=1, max_findings=4)) == 4
    assert as_findings(survivors(3), round_no=1, start=1, max_findings=0) == []
    assert as_findings([], round_no=1, start=1, max_findings=5) == []
    assert [f.id for f in as_findings(survivors(3), round_no=1, start=1, max_findings=1)] == [
        "r1-1"
    ]
