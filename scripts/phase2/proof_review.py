from dataclasses import replace

import pytest
from test_testsfirst import branch, prove_it

from forge import actions, repro
from forge.gate import GateResult

from conftest import commit_file


@pytest.mark.parametrize(
    "cmd,code,tail,expected",
    [
        ("pytest -q", 1, "AssertionError: 1 failed\n1 error in 0.1s", "broken"),
        ("pytest -q", 1, "1 failed, 1 error in 0.1s", "broken"),
        ("pytest -q", 1, "AssertionError: 1 error\n1 failed in 0.1s", "fails"),
        ("pytest -qq", 1, "FAILED test_x.py::test_x - AssertionError", "fails"),
        ("pytest -qq", 1, "ERROR test_x.py::test_x - Exception", "broken"),
        ("pytest -q", 5, "no tests ran", "broken"),
        ("vitest run", 1, " Tests  1 failed | 2 passed (3)", "fails"),
        ("vitest run", 1, " Files  1 failed (1)", "broken"),
        ("custom", 1, "", "fails"),
        ("custom", 2, "", "broken"),
        ("custom", 0, "", "passes"),
    ],
)
def test_actual_failure_required(cmd, code, tail, expected, cfg, repo, monkeypatch):
    (repo / "t.py").write_text("")
    cfg = replace(cfg, review=replace(cfg.review, repro_command=cmd + " {file}"))

    def fake(command, *args, **kw):
        return GateResult(code == 0, code, 0.1, tail, command)

    monkeypatch.setattr(repro, "run_gate", fake)
    assert repro.run_test(cfg, repo, "t.py") == expected


@pytest.mark.parametrize(
    "code,tail,expected",
    [
        (2, "", "error"),
        (1, "1 error in 0.1s", "error"),
        (1, "1 failed in 0.1s", "proved"),
        (0, "1 passed in 0.1s", "not-proved"),
    ],
)
def test_base_proof(repo, tmp_path, code, tail, expected):
    base = branch(repo)
    commit_file(repo, "test_new.py", "assert False")

    def fake(command, *args, **kw):
        return GateResult(code == 0, code, 0.1, tail, command)

    proof = prove_it(repo, base, tmp_path, command="pytest -q {files}", runner=fake)
    assert proof.status == expected


def test_warn_mode_still_reports_error(project):
    b = project.tracker.create("test")
    project.cfg = replace(project.cfg, tests=replace(project.cfg.tests, first="warn"))
    refusal, note = actions.tests_first(project, b, project.cfg.primary, "missing_base")
    assert refusal is None and "could not" in note
