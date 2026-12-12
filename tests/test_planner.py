"""Planning an epic: the plan's shape, the human's commands, and the whole
flow from plan to merged epic on fake engines."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_dispatcher import HANDOFF, Harness, finding, review_with, rule
from test_dispatcher import h as h  # noqa: F401  (the shared harness fixture)

from forge import actions, planner
from forge.api import Project
from forge.planner import PlanError, validate

from conftest import git


def child(key: str, **kw) -> dict:
    base = {
        "key": key,
        "title": f"Build {key}",
        "description": f"The {key} piece.",
        "acceptance": f"1. {key} works",
        "tier": "standard",
        "gate": f"test -f {key}.txt",
        "depends_on": [],
    }
    return {**base, **kw}


def plan(*children: dict, **kw) -> dict:
    base = {
        "split": True,
        "reason": "Two modules behind one format.",
        "children": list(children),
        "integration": "parser output feeds the renderer",
    }
    return {**base, **kw}


# ---- the plan's shape -------------------------------------------------------------------


def test_a_good_plan_and_a_no_split_plan() -> None:
    good = validate(plan(child("a"), child("b", depends_on=["a"])))
    assert [c["key"] for c in good["children"]] == ["a", "b"]
    single = validate(
        {"split": False, "reason": "Shared state and timing.", "children": [child("x")]}
    )
    assert single == {
        "split": False,
        "reason": "Shared state and timing.",
        "children": [],
        "integration": "",
    }


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ("nope", "expected a JSON object"),
        ({"split": True, "reason": "", "children": []}, "'reason' is required"),
        (plan(child("a")), "at least two children"),
        (plan(child("a"), child("a")), "'a' is used twice"),
        (plan(child("a"), child("b", tier="epic")), "tier: must be one of"),
        (plan(child("a"), child("b", gate="")), r"children\[1\].gate: required"),
        (plan(child("a"), child("b", depends_on=["zzz"])), "depends on 'zzz'"),
        (plan(child("a", depends_on=["b"]), child("b", depends_on=["a"])), "in a circle"),
        (plan(child("a"), child("b"), integration=""), "'integration' is required"),
    ],
)
def test_unusable_plans_are_named_precisely(data, message) -> None:
    with pytest.raises(PlanError, match=message):
        validate(data)


def test_the_planner_prompt_is_short_and_names_real_commands() -> None:
    from forge import brief

    text = brief.role_prompt("planner")
    assert len(text.encode()) < brief.MAX_PROMPT_BYTES
    for needle in (
        "does it split cleanly",
        "failing tests",
        "one bead on a strong model",
        "gate command",
        "integration notes",
        "forge plan submit",
    ):
        assert needle in text, needle


# ---- the human's commands -----------------------------------------------------------------


@pytest.fixture
def epic(project: Project):
    return project.tracker.create(
        "Scoreboard",
        issue_type="epic",
        description="Parse the feed and render it.",
        acceptance="1. shows the score",
    )


def test_only_a_described_epic_can_be_planned(project: Project, epic) -> None:
    task = project.tracker.create("A task", description="x")
    assert "not an epic" in planner.request(project, task.id).message
    bare = project.tracker.create("Bare", issue_type="epic")
    assert "no description to plan from" in planner.request(project, bare.id).message
    assert planner.request(project, epic.id).ok
    got = project.tracker.show(epic.id)
    assert (got.loop, got.assignee) == ("planning", "Planner")


def test_show_approve_and_reject(project: Project, epic, repo: Path) -> None:
    assert "has no plan yet" in planner.show(project, epic.id).message
    planner.request(project, epic.id)
    bad = planner.submit(project, epic.id, plan(child("a")))
    assert not bad.ok and "at least two children" in bad.message
    assert planner.submit(project, epic.id, plan(child("a"), child("b", depends_on=["a"]))).ok
    assert planner.conclude(project, project.tracker.show(epic.id)) == "plan-review"
    got = project.tracker.show(epic.id)
    assert (got.loop, got.assignee) == ("plan-review", "sam")
    assert f"forge plan show {epic.id}" in got.notes
    shown = planner.show(project, epic.id).message
    assert "Splits into 2 pieces." in shown and "- b [standard] (after a): Build b" in shown
    assert "gate: test -f a.txt" in shown and "Integration review will check" in shown
    # no contracts branch yet: approving would give the pieces nothing to build against
    refused = planner.approve(project, epic.id)
    assert not refused.ok and f"epic/{epic.id} does not exist" in refused.message
    git(repo, "branch", f"epic/{epic.id}", "main")
    done = planner.approve(project, epic.id)
    assert done.ok, done.message
    kids = project.tracker.list(parent=epic.id)
    assert [k.title for k in kids] == ["Build a", "Build b"]
    a, b = kids
    assert a.assignee == "Ralph" and "forge:planned" in a.labels and a.tier == "standard"
    assert a.metadata == {
        "forge.base": f"epic/{epic.id}",
        "forge.gate": "test -f a.txt",
        "forge.review": "gate",
    }
    assert [d.id for d in b.open_blockers] == [a.id]
    assert f"already on `epic/{epic.id}`" in a.description
    assert project.tracker.show(epic.id).loop == "planned"
    assert not planner.approve(project, epic.id).ok  # not waiting for approval any more


def test_a_rejected_plan_goes_back_to_the_planner_with_the_reason(project: Project, epic) -> None:
    planner.request(project, epic.id)
    planner.submit(project, epic.id, plan(child("a"), child("b")))
    planner.conclude(project, project.tracker.show(epic.id))
    assert not planner.reject(project, epic.id, " ").ok
    assert planner.reject(project, epic.id, "Split the renderer in two.").ok
    got = project.tracker.show(epic.id)
    assert (got.loop, got.assignee) == ("planning", "Planner")
    assert "The plan was sent back: Split the renderer in two." in got.notes
    from forge import brief

    text = brief.build(project, got, brief.Context(role="planner"))
    assert "Your earlier plan was sent back by sam: Split the renderer in two." in text


def test_an_interrupted_approve_does_not_create_children_twice(
    project: Project, epic, repo: Path
) -> None:
    git(repo, "branch", f"epic/{epic.id}", "main")
    planner.request(project, epic.id)
    planner.submit(project, epic.id, plan(child("a"), child("b")))
    planner.conclude(project, project.tracker.show(epic.id))
    real = project.tracker.create
    calls = {"n": 0}

    def flaky(*args, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("bd is locked")
        return real(*args, **kw)

    project.tracker.create = flaky  # type: ignore[method-assign]
    with pytest.raises(OSError):
        planner.approve(project, epic.id)
    project.tracker.create = real  # type: ignore[method-assign]
    assert planner.approve(project, epic.id).ok
    assert [k.title for k in project.tracker.list(parent=epic.id)] == ["Build a", "Build b"]


# ---- the whole flow -------------------------------------------------------------------------


def piece(name: str) -> list[dict]:
    cmd = f'echo "{name}" > {name}.txt && git add -A && git commit -q -m "[$FORGE_BEAD] {name}"'
    return [{"run": ["sh", "-c", cmd]}, {"run": HANDOFF}]


CONTRACT = [
    {
        "commit": {
            "path": "contract/format.md",
            "text": "a.txt then b.txt\n",
            "message": "[epic] contracts",
        }
    },
]


def start_epic(h: Harness, *children: dict):
    epic = h.project.tracker.create(
        "Scoreboard",
        issue_type="epic",
        description="Parse the feed and render it.",
        acceptance="1. shows the score",
        priority=1,
    )
    assert planner.request(h.project, epic.id).ok
    h.engines.plan(
        {
            "match": {"role": "planner"},
            "steps": [*CONTRACT, {"result": {"structured": plan(*children)}}],
        },
    )
    h.run(merge=True)
    return epic


def test_an_epic_goes_from_plan_to_merged_through_parallel_pieces(h: Harness) -> None:
    epic = start_epic(h, child("a"), child("b"), child("c", depends_on=["a"], tier="hard"))
    got = h.show(epic.id)
    assert got.loop == "plan-review" and got.assignee == "sam"
    assert any("Plan ready for" in text and sound for text, sound in h.notes)
    primary = h.project.cfg.primary
    assert git(primary, "show", f"epic/{epic.id}:contract/format.md") == "a.txt then b.txt"
    planner_call = h.engines.calls()[0]
    assert planner_call["role"] == "planner"
    argv = planner_call["argv"]
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5"
    assert argv[argv.index("--effort") + 1] == "high"
    assert (
        "# Your role: planner" in argv[1] and "Decide whether this epic splits cleanly" in argv[1]
    )
    assert git(Path(planner_call["cwd"]), "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"  # freed

    assert planner.approve(h.project, epic.id).ok
    kids = {k.title.split()[-1]: k for k in h.project.tracker.list(parent=epic.id)}
    h.engines.plan(
        *[
            {"match": {"role": "coder", "bead": kids[name].id}, "steps": piece(name)}
            for name in ("a", "b", "c")
        ],
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    got = h.show(epic.id)
    assert (got.loop, got.status, got.assignee) == ("accept", "closed", "sam"), h.log()
    for name in ("a", "b", "c"):
        assert (primary / f"{name}.txt").read_text() == f"{name}\n"
        kid = h.show(kids[name].id)
        assert (kid.loop, kid.status) == ("done", "closed")
        assert "no model review for this bead" in kid.notes
    assert (primary / "contract" / "format.md").exists()
    roles = [(c["role"], c["bead"]) for c in h.engines.calls()]
    assert roles.count(("reviewer", epic.id)) == 1
    assert [r for r in roles if r[0] == "reviewer"] == [("reviewer", epic.id)]  # none per piece
    assert all(role != "judge" for role, _ in roles)
    # c waited for a, and was built on top of it
    order = [bead for role, bead in roles if role == "coder"]
    assert order.index(kids["a"].id) < order.index(kids["c"].id)
    c_call = next(c for c in h.engines.calls() if c["bead"] == kids["c"].id)
    assert c_call["argv"][c_call["argv"].index("--model") + 1] == "claude-opus-5-5"  # tier hard
    assert f"based on `epic/{epic.id}`" in c_call["argv"][1]
    assert "Gate: `test -f c.txt`" in c_call["argv"][1]
    # the integration review ran on the strong route with the planner's notes
    review_call = next(c for c in h.engines.calls() if c["role"] == "reviewer")
    rargv = review_call["argv"]
    assert rargv[rargv.index("--model") + 1] == "claude-opus-5-5"
    assert "## This is an integration review" in rargv[1]
    assert "parser output feeds the renderer" in rargv[1] and "Review mode: full" in rargv[1]
    merges = git(primary, "log", "--merges", "--format=%s", "main").splitlines()
    assert merges[0] == f"Merge epic/{epic.id}: Scoreboard [{epic.id}]"
    assert len(merges) == 4  # three pieces into the epic branch, the epic into main


def test_a_piece_whose_contract_test_fails_is_not_merged(h: Harness) -> None:
    epic = start_epic(h, child("a"), child("b"))
    planner.approve(h.project, epic.id)
    kids = {k.title.split()[-1]: k for k in h.project.tracker.list(parent=epic.id)}
    h.engines.plan(
        {"match": {"role": "coder", "bead": kids["a"].id}, "steps": piece("a")},
        {"match": {"role": "coder", "bead": kids["b"].id}, "steps": piece("not-b")},
    )
    h.run(merge=True)
    assert h.show(kids["a"].id).loop == "done"
    b = h.show(kids["b"].id)
    assert b.loop != "done" and b.tier == "hard"  # the gate failed twice: promoted, not merged
    assert h.show(epic.id).loop == "planned"  # the epic waits for its last piece


def test_an_integration_finding_goes_back_to_the_coder_on_the_epic_branch(h: Harness) -> None:
    epic = start_epic(h, child("a"), child("b"))
    planner.approve(h.project, epic.id)
    kids = {k.title.split()[-1]: k for k in h.project.tracker.list(parent=epic.id)}
    join = finding(file="b.txt", title="b reads the field a writes in other units")
    h.engines.plan(
        *[{"match": {"role": "coder", "bead": kids[n].id}, "steps": piece(n)} for n in ("a", "b")],
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(join)},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "bead": epic.id}, "steps": piece("joinfix")},
        {"match": {"role": "reviewer", "n": 2}, "steps": review_with()},
    )
    h.run(merge=True)
    got = h.show(epic.id)
    assert (got.loop, got.status) == ("accept", "closed"), h.log()
    fix = next(c for c in h.engines.calls() if c["role"] == "coder" and c["bead"] == epic.id)
    assert "b reads the field a writes in other units" in fix["argv"][1]
    assert (h.project.cfg.primary / "joinfix.txt").exists()


def test_an_epic_that_does_not_split_becomes_one_hard_bead(h: Harness) -> None:
    epic = h.project.tracker.create(
        "Firmware timing",
        issue_type="epic",
        description="Interrupts and a shared buffer.",
    )
    planner.request(h.project, epic.id)
    h.engines.plan(
        {
            "match": {"role": "planner"},
            "steps": [
                {
                    "result": {
                        "structured": {
                            "split": False,
                            "reason": "Shared state and timing; the parts cannot be judged apart.",
                            "children": [],
                            "integration": "",
                        }
                    }
                }
            ],
        },
        {"match": {"role": "coder"}, "steps": piece("firmware")},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    got = h.show(epic.id)
    assert got.tier == "hard" and got.loop == "accept", h.log()
    assert "The planner keeps this as one bead: Shared state and timing" in got.notes
    coder = next(c for c in h.engines.calls() if c["role"] == "coder")
    assert coder["argv"][coder["argv"].index("--model") + 1] == "claude-opus-5-5"
    assert h.project.tracker.list(parent=epic.id) == []


def test_a_planner_with_no_usable_plan_is_retried_once_then_parked(h: Harness) -> None:
    epic = h.project.tracker.create("Vague", issue_type="epic", description="Make it better.")
    planner.request(h.project, epic.id)
    h.engines.plan({"match": {"role": "planner"}, "steps": [{"say": "I have thoughts."}]})
    h.run()
    got = h.show(epic.id)
    assert (got.loop, got.assignee) == ("parked", "sam")
    assert "Planner gave no usable plan" in got.notes
    assert [c["role"] for c in h.engines.calls()] == ["planner", "planner"]
    assert actions.status(h.project).ok


# ---- regressions from the milestone 5-7 review ------------------------------------------------


def test_a_rejected_plan_is_replaced_by_the_planners_next_answer(h: Harness) -> None:
    epic = start_epic(h, child("a"), child("b"))
    assert planner.reject(h.project, epic.id, "Three pieces, please.").ok
    assert planner.load(h.project, epic.id) is None  # the old plan is set aside
    assert len(list(h.project.store.bead_dir(epic.id).glob("plan-replaced-*.json"))) == 1
    h.engines.plan(
        {
            "match": {"role": "planner"},
            "steps": [{"result": {"structured": plan(child("c"), child("d"), child("e"))}}],
        },
    )
    h.run()
    new = planner.load(h.project, epic.id)
    assert new is not None and [c["key"] for c in new["children"]] == ["c", "d", "e"]
    assert h.show(epic.id).loop == "plan-review"


def test_pieces_made_by_an_interrupted_approve_do_not_start_and_die_with_a_rejected_plan(
    h: Harness,
) -> None:
    epic = start_epic(h, child("a"), child("b"))
    real = h.project.tracker.create
    calls = {"n": 0}

    def flaky(*args, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("bd is locked")
        return real(*args, **kw)

    h.project.tracker.create = flaky  # type: ignore[method-assign]
    with pytest.raises(OSError):
        planner.approve(h.project, epic.id)
    h.project.tracker.create = real  # type: ignore[method-assign]
    (early,) = [k for k in h.project.tracker.list(parent=epic.id) if "forge:planned" in k.labels]
    h.engines.plan({"match": {"role": "coder"}, "steps": piece("a")})
    before = len(h.engines.calls())
    h.run()
    assert len(h.engines.calls()) == before  # the plan is not approved: nothing starts
    assert h.show(early.id).loop is None
    assert planner.reject(h.project, epic.id, "Start over.").ok
    assert h.show(early.id).status == "closed"
    assert h.project.store.bead_state(epic.id)["children"] == {}


def test_an_epic_does_not_integrate_around_a_piece_that_was_closed_by_hand(h: Harness) -> None:
    from forge.beads import Update

    epic = start_epic(h, child("a"), child("b"))
    planner.approve(h.project, epic.id)
    kids = {k.title.split()[-1]: k for k in h.project.tracker.list(parent=epic.id)}
    h.project.tracker.update(kids["b"].id, Update(status="closed", note="closed by hand"))
    h.engines.plan(
        {"match": {"role": "coder", "bead": kids["a"].id}, "steps": piece("a")},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    got = h.show(epic.id)
    assert (got.loop, got.assignee) == ("parked", "sam"), h.log()
    assert "a piece of the plan is missing" in got.notes
    assert f"{kids['b'].id} (b) was closed without being merged" in got.notes
    assert not (h.project.cfg.primary / "a.txt").exists()  # nothing reached main
    assert all(c["role"] != "reviewer" for c in h.engines.calls())


def test_too_many_pieces_is_refused() -> None:
    with pytest.raises(PlanError, match="too fine a split"):
        validate(plan(*[child(f"k{i}") for i in range(13)]))


def test_an_epic_branch_checked_out_elsewhere_is_not_moved_under_that_worktree(
    h: Harness, tmp_path: Path
) -> None:
    from forge import mergequeue

    epic = start_epic(h, child("a"), child("b"))
    planner.approve(h.project, epic.id)
    kids = {k.title.split()[-1]: k for k in h.project.tracker.list(parent=epic.id)}
    primary = h.project.cfg.primary
    elsewhere = tmp_path / "elsewhere"
    git(primary, "worktree", "add", "-q", str(elsewhere), f"epic/{epic.id}")
    (elsewhere / "scratch.txt").write_text("someone is working here\n")
    h.engines.plan({"match": {"role": "coder", "bead": kids["a"].id}, "steps": piece("a")})
    h.run(merge=True)
    a = h.show(kids["a"].id)
    assert a.loop == "merge-wait", h.log()  # it waits; the branch was not moved
    assert "with uncommitted changes" in h.log()
    (elsewhere / "scratch.txt").unlink()
    outcome = mergequeue.merge_one(h.project, a)
    assert outcome.status == "merged", outcome
    # the worktree was detached first, so its files do not silently fall behind
    assert git(elsewhere, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
    assert git(elsewhere, "status", "--porcelain") == ""
    assert "a.txt" in git(primary, "ls-tree", "--name-only", f"epic/{epic.id}")


def test_interrupted_approval_cannot_resume_with_new_dependencies(
    project: Project, epic, repo: Path, monkeypatch
) -> None:
    git(repo, "branch", f"epic/{epic.id}", "main")
    planner.request(project, epic.id)
    a = child("a", writes=["index.html"])
    assert planner.submit(project, epic.id, plan(a, child("b", writes=["other.html"]))).ok
    planner.conclude(project, project.tracker.show(epic.id))
    create = project.tracker.create

    def interrupt(title, **kw):
        if title == "Build b":
            raise OSError("tracker busy")
        return create(title, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(project.tracker, "create", interrupt)
        with pytest.raises(OSError):
            planner.approve(project, epic.id)
    revised = plan(child("b", writes=["index.html"]), a)
    assert planner.validate(revised)["waves"] == [["b"], ["a"]]
    assert planner.submit(project, epic.id, revised).ok
    result = planner.approve(project, epic.id)
    assert not result.ok and "forge plan reject" in result.message
    assert [c.title for c in project.tracker.list(parent=epic.id)] == ["Build a"]
    assert planner.reject(project, epic.id, "Replan the overlapping files").ok
    assert not planner.children_left(project, epic)
