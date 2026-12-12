"""Offline checks on the phase two benchmark. No model or credentials needed."""

import importlib

import pytest


@pytest.fixture
def bench(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("forge_benchmark")


def test_grading_refuses_no_change_and_test_tampering(bench, tmp_path):
    tree = tmp_path / "work"
    tree.mkdir()
    (tree / "module.py").write_text("initial")
    (tree / "test.py").write_text("locked")
    before = bench.snapshot(tree)
    assert bench.changes(tree, before, ["module.py"]) == []
    (tree / "module.py").write_text("changed")
    assert bench.changes(tree, before, ["module.py"]) == ["module.py"]
    (tree / "test.py").write_text("tampered")
    with pytest.raises(ValueError):
        bench.changes(tree, before, ["module.py"])
    (tree / "test.py").write_text("locked")
    (tree / "module.py").unlink()
    (tree / "module.py").symlink_to(tmp_path / "secret")
    with pytest.raises(ValueError):
        bench.changes(tree, before, ["module.py"])


def test_comparison_counts_corrections_and_keeps_incomplete_pairs_out(bench):
    row = dict(
        case="a",
        engine="codex",
        status="returned",
        seconds=2,
        gate_seconds=1,
        input=4,
        cached=2,
        output=3,
    )
    rows = [
        row,
        {**row, "status": "accepted"},
        {**row, "engine": "freehand", "status": "accepted"},
        {**row, "case": "b", "status": "accepted"},
        {**row, "case": "b", "engine": "freehand", "status": "limit", "input": None},
    ]
    totals = bench.paired(rows)
    assert totals["cases"] == ["a"]
    assert totals["codex"] == dict(seconds=6, input=8, cached=4, output=6, returns=1)
    assert totals["freehand"]["seconds"] == 3
    assert bench.paired(rows[3:])["cases"] == []


def test_candidate_needs_real_test_results(bench):
    assert not bench.passed(0, "0 passed")
    assert not bench.passed(1, "2 passed")
    assert not bench.passed(0, "no tests ran")
    assert bench.passed(0, "12 passed in 0.20s")


def test_limit_is_not_a_failed_or_zero_token_solution(bench, tmp_path):
    from types import SimpleNamespace

    from forge.events import RateInfo, Totals

    t = Totals(finished=True, is_error=True, rate=RateInfo(rejected=True))
    result = SimpleNamespace(totals=t, wall_seconds=1.3, exit_code=1, timed_out=False)
    row, patch, feedback = bench.evaluate("plan", "freehand", 1, tmp_path, {}, result)
    assert row["status"] == "limit" and row["input"] is None and row["output"] is None
    assert not patch and not feedback


def test_no_handoff_is_not_acceptance(bench, tmp_path):
    from types import SimpleNamespace

    from forge.events import Totals

    t = Totals(finished=True, last_text="all good", sent={"input": 50})
    result = SimpleNamespace(totals=t, wall_seconds=1.3, exit_code=0, timed_out=False)
    row, _, reason = bench.evaluate("plan", "codex", 1, tmp_path, {}, result)
    assert row["status"] == "returned" and reason


def test_unmatched_runs_dont_turn_into_zero_cost_results(bench):
    assert bench.paired([]) == {"cases": []}


def test_grading_requires_full_suite_and_final_summary(bench):
    assert not bench.passed(0, "32 passed in 0.04s\n1 error in 0.02s", 32)
    assert not bench.passed(0, "1 passed in 0.04s", 32)
    assert bench.passed(0, "32 passed in 0.04s\n", 32)


def test_runtime_copy_excludes_unrelated_files_and_extra_packages(bench, tmp_path):
    python = tmp_path / "python"
    py = python / "bin/python3.13"
    py.parent.mkdir(parents=True)
    py.write_text("python")
    site = python / "lib/python3.13/site-packages"
    site.mkdir(parents=True)
    (site / "private_module.py").write_text("unrelated")
    (python / "other").write_text("unrelated")
    target = tmp_path / "dest"
    bench.copy_runtime(python, target)
    assert (target / "bin/python3.13").is_file()
    assert not (target / "other").exists()
    assert not (target / "lib/python3.13/site-packages/private_module.py").exists()


def test_turn_cap_ends_one_attempt_not_whole_arm(bench, tmp_path):
    from types import SimpleNamespace

    from forge.events import Totals

    t = Totals(finished=True, is_error=True, subtype="error_max_turns", turns=16)
    result = SimpleNamespace(totals=t, wall_seconds=5, exit_code=0, timed_out=False)
    row, _, _ = bench.evaluate("proof", "freehand", 1, tmp_path, {}, result)
    assert row["status"] == "turn_limit"


def test_report_retains_failed_unpaired_attempts_and_missing_usage(bench):
    from forge.gate import GateResult

    gate = GateResult(
        False,
        1,
        1,
        "FAILED tests/test_hold.py::test_a - oops\n"
        "FAILED tests/test_planfile.py::test_b\n2 failed, 30 passed in 1s",
        "pytest",
    )
    assert bench.failures(gate.tail) == {"hidden": 1, "regression": 1}
    rows = [
        dict(
            case="a",
            engine="codex",
            status="returned",
            seconds=1,
            gate_seconds=2,
            input=12,
            cached=1,
            output=10,
        ),
        dict(
            case="a",
            engine="freehand",
            status="limit",
            seconds=1,
            gate_seconds=0,
            input=None,
            cached=None,
            output=None,
        ),
    ]
    assert bench.summary(rows)["codex"]["returns"] == 1
    assert bench.summary(rows)["freehand"]["input"] is None


def test_uncached_counts_include_freehand_cache_writes(bench, tmp_path):
    from types import SimpleNamespace

    from forge import engines
    from forge.events import Totals

    totals = Totals(finished=True)
    for event in engines.get("freehand").parse(
        dict(
            type="model_call",
            input_tokens=45,
            cached_tokens=30,
            cache_write_tokens=5,
            output_tokens=2,
        )
    ):
        totals.add(event)
    result = SimpleNamespace(totals=totals, wall_seconds=1, exit_code=0, timed_out=False)
    row, _, _ = bench.evaluate("plan", "freehand", 1, tmp_path, {}, result)
    assert (row["input"], row["cached"], row["output"]) == (15, 30, 2)


def test_generated_bytecode_does_not_disqualify_a_solution(bench, tmp_path):
    (tmp_path / "src").mkdir()
    before = bench.snapshot(tmp_path)
    cache = tmp_path / "src/__pycache__"
    cache.mkdir()
    (cache / "gate.cpython-313.pyc").write_bytes(b"bytecode")
    assert bench.changes(tmp_path, before, []) == []
    (cache / "hidden.py").write_text("real source")
    with pytest.raises(ValueError):
        bench.changes(tmp_path, before, [])


def test_trial_subprocess_can_import_forge_outside_working_directory(bench, tmp_path):
    import sys

    if sys.platform != "darwin":
        pytest.skip("macOS sandbox")
    tree = tmp_path / "trial"
    bench.prepare(tree, "proof")
    check = bench.confined_gate(
        "trial/.py/bin/python3.13 -I -B -c 'import forge;print(forge.__file__)'",
        tmp_path,
        timeout=15,
    )
    assert check.passed and str(tree / "src/forge") in check.tail


@pytest.mark.parametrize(
    ("engine", "event"),
    [
        ("codex", {"type": "turn.completed"}),
        ("freehand", {"type": "model_call"}),
    ],
)
def test_empty_provider_usage_stays_unknown(bench, tmp_path, engine, event):
    from types import SimpleNamespace

    from forge.events import Totals

    totals = Totals(finished=True)
    for e in bench.engines.get(engine).parse(event):
        totals.add(e)
    result = SimpleNamespace(totals=totals, wall_seconds=1, exit_code=0, timed_out=False)
    row, _, _ = bench.evaluate("plan", engine, 1, tmp_path, {}, result)
    assert row["input"] is row["cached"] is row["output"] is None


def test_failures_outside_gate_tail_are_not_lost(bench):
    from forge.gate import tail

    text = "\n".join(f"FAILED tests/test_actions.py::test_{i}" for i in range(60))
    counts = bench.failures(tail(text + "\n60 failed in 3.00s"))
    assert counts == {"regression": 59, "unclassified": 1}


def test_review_findings_return_an_initially_green_proof_candidate(bench, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from forge.events import Totals
    from forge.gate import GateResult

    before = bench.snapshot(tmp_path)
    path = tmp_path / "src/forge/gate.py"
    path.parent.mkdir(parents=True)
    path.write_text("# trial")
    totals = Totals(
        finished=True, last_text='FORGE_HANDOFF {"summary":"proof","files":["src/forge/gate.py"]}'
    )
    result = SimpleNamespace(totals=totals, wall_seconds=3, timed_out=False, exit_code=0)

    def check(key, patch, *, audit=False):
        if audit:
            return GateResult(
                False,
                1,
                1,
                "FAILED tests/test_audit.py::test_suite\n1 failed, 16 passed in 2.0s",
                "pytest",
            )
        return GateResult(True, 0, 1, "40 passed in 0.5s", "pytest")

    monkeypatch.setattr(bench, "grade", check)
    row, patch, feedback = bench.evaluate("proof", "codex", 1, tmp_path, before, result)
    assert row["status"] == "returned" and row["failures"] == {"audit": 1}
    assert patch and "test_suite" in feedback
