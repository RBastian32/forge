"""End-to-end checks for task-aware dispatch, planning and the desktop snapshot."""

import json
from dataclasses import replace

import pytest
from test_adaptive import ALT, HOME, setup
from test_dispatcher import code, harness_with
from test_planfile import task, write
from test_planner import child, plan

from forge import lessons, planfile, planner, ui
from forge.beads import Bead
from forge.records import Store


def past(store, route, key, kind, seconds):
    store.session_record(
        dict(
            role="coder",
            work_type=kind,
            tier="standard",
            bead=key,
            session=key,
            engine=route.engine,
            model=route.model,
            effort=route.effort,
            wall_seconds=seconds,
            cost_usd=1,
        )
    )
    store.event("state_changed", action="handoff", bead=key, session=key)
    store.event("state_changed", action="pass", bead=key, session="review")


def history(cfg):
    store = Store(cfg.state_dir)
    for i in range(3):
        past(store, HOME, f"h{i}", "fix", 60)
        past(store, ALT, f"a{i}", "fix", 10)
        past(store, HOME, f"rh{i}", "refactor", 30)
        past(store, ALT, f"ra{i}", "refactor", 60)


def test_work_type_ranking_does_not_mix_tasks_and_falls_back_when_sparse(tmp_path):
    r = setup(tmp_path)
    history(r.cfg)
    fix = r.choose("coder", work_type="fix")
    assert fix.route == ALT and fix.advice["scope"] == "fix"
    assert fix.advice["routes"][1]["tasks"] == 3
    assert r.choose("coder", work_type="refactor").route == HOME
    thin = r.choose("coder", work_type="feature")
    assert thin.advice["scope"] == "tier" and thin.advice["routes"][0]["tasks"] == 6


def test_conservative_classification():
    from forge.work import classify

    b = Bead("b", title="Fix the layout")
    assert classify(b) == "fix"
    assert classify(replace(b, title="Extract shared parser")) == "refactor"
    assert classify(replace(b, title="Add CSV import")) == "feature"
    assert classify(replace(b, title="Unclear change")) == ""
    assert classify(replace(b, metadata={"forge.work_type": "refactor"})) == "refactor"


def test_declaration_survives_plan_preview_dispatch_and_history(repo, engines, tmp_path):
    h = harness_with(
        repo,
        engines,
        """
[routing.standard]
coder_candidates=[{engine="codex",model="gpt-test",effort="low"}]
[budget.coder]
max_usd=0
""",
        replace=("[schedule]", "[schedule]\nadaptive='auto'\nadaptive_min_tasks=3"),
    )
    history(h.project.cfg)
    path = write(tmp_path, task("count", work_type="refactor"))
    assert planfile.apply(h.project, path, assign=True).ok
    preview = h.dispatcher().preview()[0]
    assert preview["work_type"] == "refactor" and preview["label"] == HOME.label()
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    row = h.sessions()[-1]
    assert row["work_type"] == "refactor" and row["adaptive"]["scope"] == "refactor"


def test_distinct_files_can_run_together_and_collisions_block(project, tmp_path):
    path = write(
        tmp_path,
        task("parse", writes=["src/parse.py"], work_type="fix"),
        task("draw", writes=["src/view.ts"]),
        task("extra", writes=["Src/PARSE.py"]),
        task("ship", depends_on=["draw", "extra"]),
    )
    dry = planfile.apply(project, path, dry_run=True)
    assert dry.ok, dry.message
    assert dry.data["waves"] == [["parse", "draw"], ["extra"], ["ship"]]
    assert not project.tracker.list()
    assert "parse" in dry.message and "extra" in dry.message
    real = planfile.apply(project, path, assign=True)
    assert real.ok, real.message
    ids = real.data["created"]
    assert project.tracker.show(ids["parse"]).metadata["forge.work_type"] == "fix"
    assert {b.id for b in project.tracker.show(ids["extra"]).open_blockers} == {ids["parse"]}
    assert project.tracker.ready_ids() & set(ids.values()) == {ids["parse"], ids["draw"]}
    assert not planfile.apply(project, path, assign=True).data["changed"]


def test_declared_dependencies_precede_file_order():
    data = planner.validate(
        plan(
            child("later", writes=["web"], depends_on=["first"]),
            child("first", writes=["web/app.ts"]),
            child("other", writes=["website"]),
        )
    )
    assert data["waves"] == [["first", "other"], ["later"]]
    inferred = planner.validate(
        plan(child("a", writes=["src"]), child("b", writes=["src/code.py"]))
    )
    assert inferred["children"][1]["depends_on"] == ["a"]
    assert planner.validate(inferred)["waves"] == [["a"], ["b"]]


@pytest.mark.parametrize(
    "bad",
    [
        {"work_type": "freeform"},
        {"writes": "task.py"},
        {"writes": ["../x"]},
        {"writes": ["/abs"]},
        {"writes": ["**/*.py"]},
        {"depends_on": False},
    ],
)
def test_both_plan_inputs_fail_closed(project, tmp_path, bad):
    result = planfile.apply(project, write(tmp_path, task("ok"), task("bad", **bad)), assign=True)
    assert not result.ok and not project.tracker.list()
    with pytest.raises(planner.PlanError):
        planner.validate(plan(child("ok"), child("bad", **bad)))


def test_stale_work_instructions_block_assignment(project, tmp_path):
    assert planfile.apply(project, write(tmp_path, task("x", writes=["a"], work_type="fix"))).ok
    result = planfile.apply(
        project, write(tmp_path, task("x", writes=["b"], work_type="feature")), assign=True
    )
    assert not result.ok and set(result.data["changed"]["x"]) == {"writes", "work_type"}


def test_dashboard_exposes_real_history_without_model_calls(project):
    history(project.cfg)
    lessons.add(project.cfg, "Handle empty rows")
    project.tracker.create("Fix chart", assignee=project.cfg.agents.coder, labels=["tier:standard"])
    info = ui.snapshot(project)["overview"]
    assert info["ready"] == 1 and info["lessons"] == ["Handle empty rows"]
    assert info["accepted"] == 12 and info["attempts"] == 12
    assert {r["work_type"] for r in info["routes"]} == {"fix", "refactor"}
    assert json.dumps(info)
    assert "overview" in ui.page()


def test_metrics_credit_each_route_once_on_repeated_approvals(project):
    from test_adaptive import record

    record(project.store, HOME, "one", attempt=1)
    record(project.store, ALT, "one", attempt=2)
    record(project.store, ALT, "one", attempt=3)
    summary = ui.overview(project, [], [])
    assert summary["accepted"] == 1 and summary["attempts"] == 3
    assert [row["accepted"] for row in summary["routes"]] == [1, 1]


def test_bad_memory_file_does_not_break_dashboard(project):
    b = project.tracker.create("Fix a crash")
    path = lessons.path(project.cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff")
    assert ui.overview(project, [], [])["lessons"] == []
    assert ui.bead_detail(project, b.id).data["lessons"] == []
    assert path.read_bytes() == b"\xff"


def test_misspelled_writes_do_not_silently_lose_conflict_checks():
    with pytest.raises(planner.PlanError, match="write"):
        planner.validate(plan(child("a", writes=["web"]), child("b", write=["web/app.js"])))


def test_spec_instructions_offer_parallel_task_fields():
    from importlib.resources import files

    text = files("forge").joinpath("skills/forge-spec/SKILL.md").read_text()
    assert '"writes"' in text and '"work_type"' in text


def test_insights_include_coder_usage_across_rework_and_mark_unknown_history(project):
    store = project.store
    for sid, outcome in (("first", "return"), ("second", "pass"), ("pending", "")):
        store.session_record(
            dict(
                role="coder",
                work_type="fix",
                tier="standard",
                bead="one",
                session=sid,
                engine=HOME.engine,
                model=HOME.model,
                effort=HOME.effort,
                wall_seconds=15,
                input_tokens=50,
                cache_read_tokens=20,
                cache_write_tokens=10,
                output_tokens=5,
            )
        )
        store.event("state_changed", action="handoff", bead="one", session=sid)
        if outcome:
            store.event("state_changed", action=outcome, bead="one", session="review")
    past(store, ALT, "older", "fix", 60)
    rows = {r["model"]: r for r in ui.overview(project, [], [])["routes"]}
    assert rows[HOME.model]["tokens"] == 170
    assert rows[HOME.model]["cached"] == 40
    assert rows[HOME.model]["accepted"] == 1
    assert rows[ALT.model]["tokens"] is None
    past(store, HOME, "older-same-route", "fix", 60)
    assert all(r["tokens"] is None for r in ui.overview(project, [], [])["routes"])


def test_no_reported_prompt_is_unknown_instead_of_free(project):
    project.store.session_record(
        dict(
            role="coder",
            bead="one",
            session="s",
            wall_seconds=3,
            outcome="crash",
            input_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
            output_tokens=100,
        )
    )
    row = ui.overview(project, [], [])["routes"][0]
    assert row["tokens"] is None and row["cached"] is None


def test_insights_credit_reported_model_before_requested_alias(project):
    project.store.session_record(
        dict(
            role="coder",
            bead="one",
            session="s",
            wall_seconds=3,
            engine="claude",
            model="claude-opus-5-5",
            requested_model="sonnet",
        )
    )
    project.store.event("state_changed", action="handoff", bead="one", session="s")
    project.store.event("state_changed", action="pass", bead="one", session="review")
    assert ui.overview(project, [], [])["routes"][0]["model"] == "claude-opus-5-5"
