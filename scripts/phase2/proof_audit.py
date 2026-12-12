"""Post-trial checks. Keep these separate from the original benchmark score."""

import sys
from dataclasses import replace

from forge import repro
from forge.gate import GateResult


def test_log_line_is_not_a_pytest_setup_error(cfg, repo):
    (repo / "test_log.py").write_text(
        "def test_fails():\n    print('ERROR unable to connect')\n    assert False\n"
    )
    cfg = replace(
        cfg, review=replace(cfg.review, repro_command=f"{sys.executable} -m pytest -q {{file}}")
    )
    assert repro.run_test(cfg, repo, "test_log.py") == "fails"


def test_vitest_failed_suite_and_failed_test_is_inconclusive(cfg, repo, monkeypatch):
    (repo / "check.ts").write_text("")
    text = (
        "⎯⎯ Failed Suites 1 ⎯⎯\n FAIL test_y.ts [ test_y.ts ]\n"
        "Error: Cannot find module\n Test Files  2 failed (2)\n      Tests  1 failed (1)"
    )
    cfg = replace(cfg, review=replace(cfg.review, repro_command="vitest run {file}"))

    def simulate(command, *args, **kw):
        return GateResult(False, 1, 0.1, text, command)

    monkeypatch.setattr(repro, "run_gate", simulate)
    assert repro.run_test(cfg, repo, "check.ts") == "broken"
