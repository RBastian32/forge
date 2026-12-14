"""Two Forge versions, one grading contract. Tests never launch a model."""

import json

import pytest
from test_visual import browser

from forge import workflow_benchmark as ab


def test_suite_covers_five_workloads_and_the_baseline_sees_no_answers():
    assert set(ab.CASES) == {"portal", "concepts", "finance", "tasks", "maintenance"}
    for case in ab.CASES.values():
        assert len(case.checks) >= 4
        assert len({c.name for c in case.checks}) == len(case.checks)
        assert all(c.name not in case.request for c in case.checks)
    assert "prism" not in ab.CASES["portal"].request


def test_portal_observation_is_public_and_exercises_real_controls():
    browser()
    with ab.lab() as chrome:
        observed = ab.observe(chrome, "portal")
        assert "Orchard" in observed and "prism" not in observed
        assert "practice" in observed.lower()
        assert len(observed) <= 1000


def test_grader_requires_correct_categories_on_both_unseen_layouts():
    browser()
    solver = """async input => {
      const delay=()=>new Promise(r=>setTimeout(r,50));
      await delay();
      for(let i=0;i<4;i++){
        const items = document.querySelectorAll('button[aria-expanded=false]');
        if(!items.length)break;
        items.forEach(e=>e.click()); await delay();
      }
      return [...new Set([...document.querySelectorAll('[data-file]')].filter(e=>
          e.textContent.includes('Lecture material')).map(e=>e.dataset.file))].sort()
    }"""
    with ab.lab() as chrome:
        scores = ab.grade(chrome, "portal", solver)
        assert scores and all(scores.values())
        wrong = ab.grade(
            chrome, "portal", solver.replace("e.textContent.includes('Lecture material')", "true")
        )
        assert not all(wrong.values())
        assert not any(ab.grade(chrome, "portal", "async () => []").values())
        assert not any(ab.grade(chrome, "portal", "() => {throw new Error('broken')}").values())


def test_each_control_has_a_real_answer_and_detects_a_regression():
    browser()
    with ab.lab() as chrome:
        for name in ["concepts", "finance", "tasks", "maintenance"]:
            assert not any(ab.grade(chrome, name, "async () => null").values())
        results = ab.grade(
            chrome,
            "tasks",
            "rows=>rows.filter(r=>!r.done).sort((a,b)=>a.due.localeCompare(b.due)||a.id.localeCompare(b.id)).map(r=>r.id)",
        )
        assert all(results.values())


def test_scores_dont_omit_failed_pairs_or_count_missing_prices_as_free():
    rows = [
        dict(
            case="portal",
            arm=arm,
            first={"a": True, "b": False},
            final={"a": True, "b": True},
            calls=[dict(seconds=2, tokens=9, cost=None)],
            repair=True,
            first_seconds=1,
        )
        for arm in ["baseline", "discovery"]
    ]
    result = ab.summary(rows)
    assert result["baseline"]["first_pass"] == 0 and result["discovery"]["accepted"] == 1
    assert result["baseline"]["estimated_usd"] is None
    assert result["discovery"]["tokens"] == 9
    with pytest.raises(ValueError):
        ab.summary(rows[:1])
    with pytest.raises(ValueError):
        ab.summary(rows + [rows[1]])


def test_trial_uses_real_plan_dependencies_and_only_gives_public_observations(tmp_path):
    browser()
    seen = []

    def ask(role, prompt, fields):
        seen.append((role, prompt))
        if role == "planner":
            return {
                "check": "Inspect the sample portal",
                "goal": "Import files",
                "validation": "Check repeat import",
            }
        if role == "reviewer":
            return {"problem": ""}
        return {"code": "() => []"}

    with ab.lab() as chrome:
        row = ab.trial(tmp_path, "portal", chrome, ask)
    assert row["held"] and row["verified"] and row["repair"]
    assert all("prism" not in p for _, p in seen)
    assert "Orchard" in [p for role, p in seen if role == "coder"][0]
    assert row["final"] and not all(row["final"].values())
    assert row["state"] == "verify"


def test_replay_is_offline_and_refuses_a_changed_contract(tmp_path, monkeypatch):
    browser()
    monkeypatch.setattr(ab, "live_call", lambda *a: pytest.fail("model launched"))
    src = "() => null"
    row = dict(case="tasks", arm="baseline", code=src, initial=src, contract=ab.digest("tasks"))
    path = tmp_path / "one.json"
    path.write_text(json.dumps(row))
    with ab.lab() as chrome:
        replayed = ab.replay(chrome, path)
        assert replayed["final"] and not any(replayed["final"].values())
        path.write_text(json.dumps(dict(row, contract="stale")))
        with pytest.raises(ValueError):
            ab.replay(chrome, path)


def test_portal_deadline_is_part_of_acceptance(monkeypatch):
    browser()
    monkeypatch.setitem(
        ab.CASES, "portal", ab.Case("time", (ab.Check("timed", "<main></main>", ["a"]),))
    )
    with ab.lab() as chrome:
        slow = 'async ()=>{await new Promise(r=>setTimeout(r,2100));return ["a"]}'
        assert ab.grade(chrome, "portal", slow) == {"timed": False}


def test_working_time_includes_rework_and_excludes_incomplete_cases():
    rows = []
    for arm in ab.ARMS:
        for name, first, final in [
            ("tasks", True, True),
            ("portal", False, True),
            ("finance", False, False),
        ]:
            rows.append(
                dict(
                    arm=arm,
                    case=name,
                    first={"test": first},
                    final={"test": final},
                    calls=[dict(tokens=10, cost=None, seconds=2)],
                    repair=not first,
                    first_seconds=2,
                    seconds=6,
                )
            )
    result = ab.summary(rows)
    assert result["baseline"]["working_seconds"] == {"tasks": 2, "portal": 6, "finance": None}
    assert result["discovery"]["elapsed_seconds"] == 18


def test_malformed_attempt_cannot_be_a_success():
    rows = [
        dict(arm=a, case="portal", first={}, final={}, calls=[], repair=False, first_seconds=0)
        for a in ab.ARMS
    ]
    with pytest.raises(ValueError):
        ab.summary(rows)


def test_coder_gets_validation_and_matching_sample(tmp_path):
    browser()
    calls = []

    def ask(role, prompt, fields):
        calls.append((role, prompt))
        if role == "planner":
            return dict(goal="build", check="See a task", validation="VERIFY_MARKER")
        if role == "reviewer":
            return dict(problem="")
        return dict(code="() => []")

    with ab.lab() as chrome:
        ab.trial(tmp_path, "tasks", chrome, ask)
    for role, prompt in calls:
        if role != "planner":
            assert "VERIFY_MARKER" in prompt and "2025-09-08" in prompt


def test_finance_disallows_collapsing_months_and_pending_debits():
    browser()
    with ab.lab() as chrome:
        bad = """rows=>{let r=[...new Map(rows.filter(r=>r.state!=="pending")
          .map(r=>[r.ref||r.id,r])).values()];return {[(r[0].date||r[0].day).slice(0,7)]:
          r.reduce((n,s)=>n+(s.minor??Math.round(-100*s.amount)),0)}}"""
        assert not all(ab.grade(chrome, "finance", bad).values())
        assert not any(ab.grade(chrome, "tasks", "()=>{let x=[]; x.push(x);return x}").values())
