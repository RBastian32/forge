from dataclasses import replace

from test_testsfirst import branch, prove_it

from forge import actions, repro
from forge.gate import GateResult

from conftest import commit_file


def test_missing_runner_is_not_proof(repo, tmp_path):
    base = branch(repo)
    commit_file(repo, "test_new.py", "assert False")
    proof = prove_it(repo, base, tmp_path, command="no_such_program {files}")
    assert proof.status == "error" and "exit" in proof.detail


def test_strict_mode_refuses_uncheckable_proof(project):
    project.cfg = replace(project.cfg, tests=replace(project.cfg.tests, first="require"))
    b = project.tracker.create("check")
    refusal, _ = actions.tests_first(project, b, project.cfg.primary, "missing_base")
    assert refusal and not refusal.ok


def test_fixture_error_is_not_a_regression(cfg, repo, monkeypatch):
    (repo / "check.py").write_text("")
    result = GateResult(False, 1, 0.1, "1 error in 0.2s", "pytest -q check.py")
    monkeypatch.setattr(repro, "run_gate", lambda *a, **kw: result)
    assert repro.run_test(cfg, repo, "check.py") == "broken"
