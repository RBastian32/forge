from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge.flaky import FlakyList, failed_tests, only_known_flaky, run_gate_with_rerun
from forge.gate import GateResult

PYTEST_OUT = """\
=========================== short test summary info ============================
FAILED tests/test_a.py::test_one - assert 1 == 2
FAILED tests/test_a.py::TestK::test_two[param x] - ValueError: boom
ERROR tests/test_b.py::test_three
FAILED tests/test_a.py::test_one - assert 1 == 2
2 failed, 1 error
"""
UNITTEST_OUT = """\
FAIL: test_x (pkg.test_mod.Case)
ERROR: test_y (pkg.test_mod.Case)
Ran 3 tests
"""


def result(passed: bool, tail: str = "", code: int | None = None) -> GateResult:
    return GateResult(passed, 0 if passed else (1 if code is None else code), 1.0, tail, "gate")


def scripted(*results: GateResult) -> tuple[list[GateResult], object]:
    queue = list(results)
    calls: list[GateResult] = []

    def runner(cmd: str, cwd: Path, **kw: object) -> GateResult:
        calls.append(queue[len(calls)])
        return calls[-1]

    return calls, runner


def test_pytest_failures_are_parsed_once_each_in_order() -> None:
    assert failed_tests(PYTEST_OUT) == [
        "tests/test_a.py::test_one",
        "tests/test_a.py::TestK::test_two[param x]",
        "tests/test_b.py::test_three",
    ]


def test_unittest_failures_are_parsed() -> None:
    assert failed_tests(UNITTEST_OUT) == ["pkg.test_mod.Case.test_x", "pkg.test_mod.Case.test_y"]


def test_no_failures_in_plain_output() -> None:
    assert failed_tests("all good\n3 passed") == []


def test_the_list_records_counts_and_reports_new(tmp_path: Path) -> None:
    flaky = FlakyList(tmp_path / ".forge" / "flaky.json")
    assert flaky.known() == set()
    assert flaky.record(["a", "b", "a"], sha="s1", now=100.0) == ["a", "b"]
    assert flaky.record(["a", "c"], sha="s2", now=200.0) == ["c"]
    rows = {e["test"]: e for e in flaky.entries()}
    assert rows["a"] == {
        "test": "a",
        "count": 2,
        "first_seen": 100.0,
        "last_seen": 200.0,
        "sha": "s2",
    }
    assert rows["b"]["count"] == 1
    assert flaky.known() == {"a", "b", "c"}
    assert FlakyList(flaky.path).known() == {"a", "b", "c"}


def test_forget(tmp_path: Path) -> None:
    flaky = FlakyList(tmp_path / "f.json")
    flaky.record(["a"])
    assert flaky.forget("a") is True
    assert flaky.forget("a") is False
    assert flaky.known() == set()


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", '{"tests": 5}', '{"tests": {"a": 1}}', ""])
def test_a_damaged_file_is_tolerated(tmp_path: Path, text: str) -> None:
    path = tmp_path / "f.json"
    path.write_text(text)
    flaky = FlakyList(path)
    assert flaky.known() == set()
    assert flaky.entries() == []
    assert flaky.record(["a"]) == ["a"]
    assert json.loads(path.read_text())["tests"]["a"]["count"] == 1


def test_a_missing_file_is_empty(tmp_path: Path) -> None:
    assert FlakyList(tmp_path / "nope" / "f.json").entries() == []


def test_a_passing_gate_is_not_rerun(tmp_path: Path) -> None:
    calls, runner = scripted(result(True))
    res, info = run_gate_with_rerun("g", tmp_path, timeout=5, runner=runner)  # type: ignore[arg-type]
    assert res.passed
    assert info == {"reruns": 0, "flaky": []}
    assert len(calls) == 1


def test_fail_then_pass_records_the_flaky_tests(tmp_path: Path) -> None:
    flaky = FlakyList(tmp_path / "f.json")
    calls, runner = scripted(result(False, PYTEST_OUT), result(True))
    res, info = run_gate_with_rerun(
        "g",
        tmp_path,
        timeout=5,
        flaky=flaky,
        sha="abc",
        runner=runner,  # type: ignore[arg-type]
    )
    assert res.passed
    assert info["reruns"] == 1
    assert info["flaky"] == failed_tests(PYTEST_OUT)
    assert flaky.known() == set(info["flaky"])
    assert flaky.entries()[0]["sha"] == "abc"


def test_fail_then_pass_without_a_list_still_reports(tmp_path: Path) -> None:
    calls, runner = scripted(result(False, PYTEST_OUT), result(True))
    _, info = run_gate_with_rerun("g", tmp_path, timeout=5, runner=runner)  # type: ignore[arg-type]
    assert info["reruns"] == 1
    assert len(info["flaky"]) == 3


def test_fail_fail_returns_the_second_result(tmp_path: Path) -> None:
    flaky = FlakyList(tmp_path / "f.json")
    second = result(False, "second")
    calls, runner = scripted(result(False, PYTEST_OUT), second)
    res, info = run_gate_with_rerun("g", tmp_path, timeout=5, flaky=flaky, runner=runner)  # type: ignore[arg-type]
    assert res is second
    assert info == {"reruns": 1, "flaky": []}
    assert flaky.known() == set()


def test_a_timeout_is_not_rerun(tmp_path: Path) -> None:
    calls, runner = scripted(result(False, "slow", code=124), result(True))
    res, info = run_gate_with_rerun("g", tmp_path, timeout=5, runner=runner)  # type: ignore[arg-type]
    assert res.timed_out
    assert info == {"reruns": 0, "flaky": []}
    assert len(calls) == 1


def test_rerun_off_runs_once(tmp_path: Path) -> None:
    calls, runner = scripted(result(False, PYTEST_OUT), result(True))
    res, info = run_gate_with_rerun("g", tmp_path, timeout=5, rerun=False, runner=runner)  # type: ignore[arg-type]
    assert not res.passed
    assert info["reruns"] == 0
    assert len(calls) == 1


def test_only_known_flaky(tmp_path: Path) -> None:
    flaky = FlakyList(tmp_path / "f.json")
    flaky.record(failed_tests(PYTEST_OUT))
    assert only_known_flaky(result(False, PYTEST_OUT), flaky)
    assert not only_known_flaky(result(False, PYTEST_OUT + "FAILED tests/new.py::test_z\n"), flaky)
    assert not only_known_flaky(result(False, "no names here"), flaky)
    assert not only_known_flaky(result(True, PYTEST_OUT), flaky)


# ---- the command ----


@pytest.fixture
def flaky_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    import argparse
    from collections.abc import Callable
    from typing import Any

    from forge import cli_more, flaky

    original = cli_more.register

    def register(add: Callable[..., Any]) -> None:
        original(add)

        def tolerant(name: str, handler: Any, help: str) -> argparse.ArgumentParser:
            try:
                return add(name, handler, help)  # type: ignore[no-any-return]
            except argparse.ArgumentError:
                return argparse.ArgumentParser()

        flaky.register(tolerant)

    monkeypatch.setattr(cli_more, "register", register)


def test_cli_list_and_forget(
    flaky_cli: None, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from forge import cli
    from forge.config import load

    assert cli.main(["flaky", "--project", str(repo)]) == 0
    assert "No flaky tests" in capsys.readouterr().out
    cfg = load(repo / "forge.toml")
    FlakyList(cfg.forge_dir / "flaky.json").record(["tests/test_a.py::test_one"])
    assert cli.main(["flaky", "list", "--project", str(repo)]) == 0
    assert "tests/test_a.py::test_one" in capsys.readouterr().out
    assert cli.main(["flaky", "forget", "nope", "--project", str(repo)]) == 1
    assert cli.main(["flaky", "forget", "tests/test_a.py::test_one", "--project", str(repo)]) == 0
    assert FlakyList(cfg.forge_dir / "flaky.json").known() == set()


def test_forget_is_human_only(flaky_cli: None, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from forge import cli

    monkeypatch.setenv("FORGE_SESSION", "s1")
    monkeypatch.setenv("FORGE_ROLE", "coder")
    assert cli.main(["flaky", "forget", "x", "--project", str(repo)]) == 2
