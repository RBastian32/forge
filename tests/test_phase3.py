"""Offline invariants for the live benchmark."""

import importlib
import json
from pathlib import Path

import pytest


@pytest.fixture
def p3(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("phase3")


def test_cases_are_real_and_keep_holdouts_out_of_workspaces(p3):
    assert 20 <= len(p3.CASES) <= 30
    assert {t.tier for t in p3.CASES.values()} == {"trivial", "standard", "hard"}
    assert {t.kind for t in p3.CASES.values()} == {"fix", "feature", "refactor"}
    for task in p3.CASES.values():
        shown, hidden = task.contracts()
        compile(shown, "contract", "exec")
        compile(hidden, "review", "exec")
        assert "def test_" in shown
        assert task.regression
        for test in p3.names(hidden):
            assert test not in p3.names(shown)


def test_calibration_requires_failing_base_and_clean_reference(p3):
    assert (
        p3.count(1, "FAILED tests/test_contract.py::test_x\n1 failed", 0, "12 passed in 0.20s")
        == 12
    )
    for status, text in [
        (0, "1 passed"),
        (1, "ERROR tests/test_contract.py"),
        (1, "FAILED tests/test_old.py"),
    ]:
        with pytest.raises(ValueError):
            p3.count(status, text, 0, "12 passed in 0.20s")
    with pytest.raises(ValueError):
        p3.count(1, "FAILED tests/test_contract.py", 0, "12 passed, 1 skipped in 0.20s")


def test_report_excludes_quota_but_counts_retry_cost_and_rejects_missing_pairs(p3):
    row = dict(
        case="a",
        tier="standard",
        engine="codex",
        attempt=1,
        status="returned",
        seconds=2,
        gate_seconds=1,
        cost_usd=1,
    )
    rows = [
        row,
        dict(row, status="accepted", attempt=2),
        dict(row, engine="freehand", status="limit", cost_usd=None),
    ]
    summary = p3.report(rows)
    assert summary["paired"] == []
    assert summary["routes"]["codex"]["seconds_per_accept"] == 6
    assert summary["routes"]["codex"]["usd_per_accept"] == 2
    assert summary["routes"]["freehand"]["tasks"] == 0
    assert summary["scored"] == 0
    rows[-1]["status"] = "accepted"
    summary = p3.report(rows)
    assert summary["paired"] == ["a"]
    assert summary["routes"]["freehand"]["usd_per_accept"] is None
    assert summary["scored"] == 0


def test_router_predictions_use_only_prior_same_tier_pairs(p3):
    rows = []
    for i in range(6):
        for engine in ("codex", "freehand"):
            rows.append(
                dict(
                    case=str(i),
                    tier="standard",
                    engine=engine,
                    attempt=1,
                    status="accepted",
                    seconds=10 if engine == "codex" else 4,
                    gate_seconds=0,
                    cost_usd=None,
                )
            )
    assert p3.report(rows)["scored"] == p3.report(rows)["correct"] == 1
    rows[-1]["seconds"] = 40
    assert p3.report(rows)["correct"] == 0
    for row in rows[-2:]:
        row["tier"] = "hard"
    assert p3.report(rows)["scored"] == 0


def test_trials_use_actual_tier_and_bounded_claude_tools(p3, tmp_path, monkeypatch):
    b = p3.bench
    monkeypatch.setattr(b, "run_session", lambda engine, launch, **kw: launch)
    launch = b.session("mixed", "claude", tmp_path, tmp_path / "log", "")
    assert launch.argv[launch.argv.index("--model") + 1] == "claude-sonnet-5-5"
    assert float(launch.argv[launch.argv.index("--max-budget-usd") + 1]) <= 1.5
    assert "--strict-mcp-config" in launch.argv
    assert "hard" in launch.argv[2]
    settings = json.loads(Path(launch.argv[launch.argv.index("--settings") + 1]).read_text())
    assert settings["sandbox"]["network"]["allowedDomains"] == []
    assert settings["sandbox"]["filesystem"]["allowWrite"] == [str(tmp_path)]


def test_ui_case_allows_the_actual_page(p3):
    assert "src/forge/data/ui.html" in p3.CASES["ack"].files


def test_brief_header_reports_tier(p3, tmp_path, monkeypatch):
    b = p3.bench
    monkeypatch.setattr(b, "run_session", lambda engine, launch, **kw: launch)
    launch = b.session("mixed", "claude", tmp_path, tmp_path / "log", "")
    assert "review round 0, tier hard" in launch.argv[2]


def test_all_cases_have_private_behavior_checks(p3):
    assert not [k for k, t in p3.CASES.items() if not p3.names(t.contracts()[1])]


def test_budget_is_counted_as_attempt_not_an_outage(p3, tmp_path):
    from types import SimpleNamespace

    from forge.events import Totals

    t = Totals(finished=True, is_error=True, subtype="error_max_budget_usd", cost_usd=1.51)
    result = SimpleNamespace(totals=t, wall_seconds=7, exit_code=1, timed_out=False)
    row, _, _ = p3.bench.evaluate("look", "claude", 1, tmp_path, {}, result)
    assert row["status"] == "budget"
    assert p3.sample([row]).attempts == 1


def test_matched_comparison_does_not_include_extra_tasks(p3):
    a = dict(
        case="a", engine="codex", status="accepted", tier="standard", seconds=1, gate_seconds=0
    )
    result = p3.report(
        [a, dict(a, engine="claude", seconds=2), dict(a, case="b", seconds=100)],
        ("codex", "claude"),
    )
    assert result["matched"]["codex"]["seconds_per_accept"] == 1
    assert result["routes"]["codex"]["seconds_per_accept"] == 50.5


def test_uncached_counts_include_writes(p3, tmp_path):
    from types import SimpleNamespace

    from forge.events import Totals

    t = Totals(
        finished=True,
        is_error=True,
        subtype="error_max_turns",
        sent={"input": 12, "cache_read": 360, "cache_write": 652},
        output_tokens=20,
    )
    result = SimpleNamespace(totals=t, wall_seconds=7, exit_code=1, timed_out=False)
    row, _, _ = p3.bench.evaluate("look", "claude", 1, tmp_path, {}, result)
    assert row["input"] == 664
    assert row["cached"] == 360


def test_memory_replay_surfaces_an_older_lesson_only_in_treatment(p3, tmp_path, monkeypatch):
    replay = importlib.import_module("phase4")
    b = p3.bench
    monkeypatch.setattr(b, "run_session", lambda engine, launch, **kw: launch)
    for treatment in (False, True):
        private = tmp_path / str(treatment)
        cfg = replay.seed(private, treatment)
        text = b.session("mixed", "claude", tmp_path, private, "").argv[2]
        assert ("worded ranges" in text) == treatment
        assert replay.lessons.load(cfg, limit=20)[0].startswith("Layout")
        assert text.count("Layout example") == 20 - int(treatment)


def test_encoding_holdout_is_malformed_utf8(p3):
    import ast

    hidden = ast.parse(p3.CASES["encoding"].contracts()[1])
    blob = next(
        n.value
        for n in ast.walk(hidden)
        if isinstance(n, ast.Constant) and isinstance(n.value, bytes)
    )
    with pytest.raises(UnicodeDecodeError):
        blob.decode("utf-8")


def test_replay_measures_type_history_and_reports_fallback(p3):
    rows = []
    for i in range(11):
        for engine in ("codex", "claude"):
            kind = "fix" if i < 5 or i == 10 else "refactor"
            fast = (engine == "codex") == (kind == "refactor")
            rows.append(
                dict(
                    engine=engine,
                    case=f"synthetic{i}",
                    tier="standard",
                    kind=kind,
                    status="accepted",
                    seconds=2 if fast else 10,
                    gate_seconds=0,
                )
            )
    result = p3.report(rows, ("codex", "claude"), by_type=True)
    assert result["predictions"][0]["scope"] == "tier"
    final = result["predictions"][-1]
    assert final["predicted"] == "claude" and final["scope"] == "fix"
