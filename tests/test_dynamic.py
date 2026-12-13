"""Dynamic dispatch with real worktrees and isolated fake engines."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_dispatcher import Harness, code, finding, harness_with, review_with, rule

from forge import board, config, ui
from forge.dispatcher import Job

from conftest import FakeEngines

DYNAMIC = "coder = 1\nreviewer = 1\ndynamic = true\nmax_coders = 3\nmax_reviewers = 2"


@pytest.fixture
def pool(repo: Path, engines: FakeEngines) -> Harness:
    return harness_with(repo, engines, "", replace=("coder = 2", DYNAMIC))


def test_every_ready_task_has_a_pair_and_jobs_grow_only_as_needed(pool: Harness) -> None:
    h = pool
    cfg = h.project.cfg
    jobs = [h.bead(f"Independent {i}") for i in range(4)]
    child = h.bead("Dependent", blocked_by=[jobs[0].id])
    preview = h.dispatcher().preview()
    assert [p["slot"] for p in preview] == ["coder-1", "coder-2", "coder-3", ""]
    assert child.id not in {p["bead"] for p in preview}
    assert not (cfg.worktree_root / "coder-2").exists()
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"sleep": 1.2}, *code()]})
    d = h.dispatcher()
    d.acquire_lock()
    try:
        assert d.tick() == 3
        live = json.loads(h.project.store.run_path.read_text())["sessions"]
        assert {s["pair"] for s in live} == {b.id for b in jobs[:3]}
        assert len({s["worktree"] for s in live}) == 3
        assert not (cfg.worktree_root / "review-2").exists()
        assert d.tick() == 0
        assert len({j.bead.id for j in d.running.values()}) == 3
    finally:
        d.shutdown()


def test_independent_review_history_and_real_handoffs_across_runs(pool: Harness) -> None:
    h = pool
    b = h.bead()
    h.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": code()},
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": code(text="hello, world\n")},
        {"match": {"role": "reviewer", "n": 2}, "steps": review_with()},
    )
    h.run(max_sessions=3)
    assert h.show(b.id).loop == "returned"
    h.run()
    assert h.show(b.id).loop == "merge-wait"
    calls = h.engines.calls()
    coders = [" ".join(r["argv"]) for r in calls if r["role"] == "coder"]
    reviews = [" ".join(r["argv"]) for r in calls if r["role"] == "reviewer"]
    assert len(coders) == len(reviews) == 2
    assert "Adds the greeting." in coders[1]
    assert all("Adds the greeting." not in r for r in reviews)
    assert "Greets the wrong planet" in reviews[1]
    assert "Does what the bead asks." in reviews[1]
    assert all("Does what the bead asks." not in r for r in coders)
    assert all(f"{b.id}/coder" in p for p in coders)
    assert all(f"{b.id}/reviewer" in p for p in reviews)
    assert {s["pair"] for s in h.sessions() if s["role"] != "judge"} == {b.id}


def test_review_affinity_yields_to_available_capacity(pool: Harness) -> None:
    h = pool
    b = h.bead()
    other = h.bead("Another")
    d = h.dispatcher()
    h.project.store.set_bead_state(b.id, review_slot="review-2")
    review = Job("review", "reviewer", b, "standard")
    assert d.free_slot(review) == "review-2"
    d.running["review-2"] = Job("judge", "judge", other, "standard")
    assert d.free_slot(review) == "review"
    assert d.preview()[0]["slot"] == "coder-1"


def test_meeting_point_gets_integration_review_before_serial_merge(pool: Harness) -> None:
    h = pool
    parts = [h.bead(f"Part {i}") for i in range(2)]
    join = h.bead("Wire up both", blocked_by=[b.id for b in parts])
    h.engines.plan(
        *[
            {"match": {"role": "coder", "bead": b.id}, "steps": code(f"{b.id}.txt")}
            for b in [*parts, join]
        ],
        {"match": {"role": "reviewer"}, "steps": [{"sleep": 0.5}, *review_with()]},
    )
    h.run(merge=True)
    calls = [c for c in h.engines.calls() if c["role"] == "reviewer"]
    assert len(calls) == 3
    assert {Path(c["cwd"]).name for c in calls[:2]} == {"review", "review-2"}
    assert calls[-1]["bead"] == join.id
    prompt = calls[-1]["argv"][1]
    assert "Integration review" in prompt
    for b in parts:
        sha = h.project.store.bead_state(b.id)["merged_sha"]
        assert b.id in prompt and sha[:12] in prompt
    assert h.project.cfg.routing.integration.model in calls[-1]["argv"]
    assert h.show(join.id).status == "closed"


def test_overflow_panel_and_limits_follow_demand(pool: Harness) -> None:
    cfg = pool.project.cfg
    live = [
        {"role": "coder", "slot": "coder-3", "bead": "tst-1", "pair": "tst-1"},
        {"role": "reviewer", "slot": "review-2", "bead": "tst-2", "pair": "tst-2"},
    ]
    panels = ui.agents(pool.project, live, [], [])
    assert {p["slot"] for p in panels if p["working"]} == {"coder-3", "review-2"}
    assert all(p["jobs"][0]["pair"] for p in panels if p["working"])
    assert "review-2" in board.seats(cfg)
    assert "coder-3" in board.seats(cfg)
    assert not any(p["slot"] == "coder-3" for p in ui.agents(pool.project, [], [], []))


def test_dynamic_limits_and_checkout_collisions(tmp_path: Path) -> None:
    base = {"project": {"human": "sam", "bead_prefix": "tst"}, "ship": {"mode": "local"}}
    slots = {"dynamic": True}
    cfg = config.from_dict({**base, "slots": slots}, tmp_path / "demo")
    assert cfg.slots.max_coders == 8 and cfg.slots.max_reviewers == 4
    assert len(cfg.all_worktrees()) == 4
    for key, bad in (("max_coders", 1), ("max_reviewers", 0), ("max_reviewers", 17)):
        with pytest.raises(config.ConfigError, match=key):
            config.from_dict({**base, "slots": {**slots, key: bad}}, tmp_path / "demo")
    for name in ["coder-4", "review-3"]:
        data = {**base, "slots": slots, "worktrees": {"merge": f"../demo-forge/{name}"}}
        with pytest.raises(config.ConfigError, match="own directory"):
            config.from_dict(data, tmp_path / "demo")


def test_dynamic_never_overlaps_declared_writers_and_preview_matches(pool: Harness) -> None:
    h = pool
    a = h.bead("Folder owner", metadata={"forge.writes": '["src/UI"]'})
    b = h.bead("File inside", metadata={"forge.writes": '["src/ui/a.ts"]'})
    other = h.bead("Safe work", metadata={"forge.writes": '["src/api.ts"]'})
    d = h.dispatcher()
    preview = {r["bead"]: r for r in d.preview()}
    assert preview[b.id]["slot"] == "" and a.id in preview[b.id]["wait"]
    assert preview[other.id]["slot"] == "coder-2"
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"sleep": 1}, *code()]})
    d.acquire_lock()
    try:
        assert d.tick() == 2
        assert {j.bead.id for j in d.running.values()} == {a.id, other.id}
        assert d.tick() == 0
    finally:
        d.shutdown()


def test_the_task_drawer_reports_a_stable_pair_and_no_private_notes(pool: Harness) -> None:
    h = pool
    b = h.bead()
    h.project.store.set_bead_state(b.id, integration_inputs={"tst-older": "a" * 40})
    detail = ui.bead_detail(h.project, b.id).data
    assert detail["pair"] == {
        "task": b.id,
        "coder": "Ralph",
        "reviewer": "Alice",
        "integration": ["tst-older"],
    }
    overview = ui.overview(h.project, [], [{"role": "judge", "slot": "review-2"}])
    assert overview["dynamic"] and overview["review_busy"] == 1
    assert (overview["slots"], overview["review_slots"]) == (3, 2)


def test_overflow_path_cannot_be_redirected_after_startup(pool: Harness) -> None:
    h = pool
    d = h.dispatcher()
    extra = h.project.cfg.worktree_root / "review-2"
    extra.parent.mkdir(exist_ok=True)
    extra.symlink_to(h.project.cfg.primary, target_is_directory=True)
    from forge.dispatcher import PrepareError

    with pytest.raises(PrepareError, match="worktree"):
        d.ensure_worktree(extra, "main")


def test_preview_never_double_books_real_jobs(pool: Harness) -> None:
    h = pool
    a, b = h.bead("First"), h.bead("Second")
    d = h.dispatcher()
    d.running["coder-1"] = Job("code", "coder", a, "standard", slot="coder-1")
    assert [(r["bead"], r["slot"]) for r in d.preview()] == [(b.id, "coder-2")]


@pytest.mark.parametrize("slot", ["review-2", "coder-2"])
@pytest.mark.parametrize("branch", [True, False])
def test_unmanaged_overflow_is_left_untouched(pool: Harness, slot: str, branch: bool) -> None:
    from forge.dispatcher import PrepareError

    from conftest import git

    d = pool.dispatcher()
    folder = d.slot_path(slot)
    flag = ["-b", "developer"] if branch else ["--detach"]
    git(pool.project.cfg.primary, "worktree", "add", *flag, str(folder), "main")
    (folder / "scratch.txt").write_text("mine")
    with pytest.raises(PrepareError, match="worktree"):
        d.ensure_worktree(folder, "main")
    assert (folder / "scratch.txt").read_text() == "mine"
    assert git(folder, "rev-parse", "--abbrev-ref", "HEAD") == ("developer" if branch else "HEAD")


def test_dynamic_preview_only_serves_forge_owned_checkouts(pool: Harness) -> None:
    from forge.preview import Previews

    d = pool.dispatcher()
    folder = d.slot_path("coder-2")
    d.ensure_worktree(folder, "main")
    (folder / "dist").mkdir()
    (folder / "dist/index.html").write_text("<title>Ready</title>")
    service = Previews()
    try:
        result = service.status(pool.project.cfg, "coder-2")
        assert result.ok and result.data["url"]
        assert not service.status(pool.project.cfg, "coder-3").ok
    finally:
        service.close()


def test_claimed_files_remain_reserved_while_waiting_for_review(pool: Harness) -> None:
    h = pool
    meta = {"forge.writes": '["shared.py"]'}
    first = h.bead("Write", metadata=meta)
    next_task = h.bead("Then edit", metadata=meta)
    h.engines.plan({"match": {"role": "coder"}, "steps": code("shared.py")})
    h.run(max_sessions=1)
    assert h.show(first.id).loop == "review"
    d = h.dispatcher()
    # Both review slots occupied by unrelated work, no live session for first.
    for slot in ("review", "review-2"):
        d.running[slot] = Job("review", "reviewer", h.bead("Other"), "standard", slot=slot)
    rows = {r["bead"]: r for r in d.preview()}
    assert first.id in (rows[next_task.id]["wait"] or "")


def test_same_branch_is_reserved_even_without_write_declarations(pool: Harness) -> None:
    meta = {"forge.branch": "feat/shared"}
    first = pool.bead("First", metadata=meta)
    second = pool.bead("Second", metadata=meta)
    rows = {r["bead"]: r for r in pool.dispatcher().preview()}
    assert rows[second.id]["slot"] == "" and first.id in rows[second.id]["wait"]


def test_prepare_never_steals_an_active_branch(pool: Harness) -> None:
    from forge import gitops
    from forge.dispatcher import PrepareError

    d = pool.dispatcher()
    meta = {"forge.branch": "feat/shared"}
    first = Job("code", "coder", pool.bead("First", metadata=meta), "standard", slot="coder-1")
    first.choice = d.route_for(first)
    d.prepare(first)
    d.running[first.slot] = first
    second = Job("code", "coder", pool.bead("Second", metadata=meta), "standard", slot="coder-2")
    second.choice = d.route_for(second)
    with pytest.raises(PrepareError):
        d.prepare(second)
    assert gitops.current_branch(d.slot_path(first.slot)) == "feat/shared"


def test_merge_retirement_cannot_detach_the_next_worker(pool: Harness, monkeypatch) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from forge import gitops, mergequeue

    d = pool.dispatcher()
    first = Job("code", "coder", pool.bead("First"), "standard", slot="coder-1")
    first.choice = d.route_for(first)
    branch = d.prepare(first).branch
    second = Job("code", "coder", pool.bead("Second"), "standard", slot="coder-1")
    second.choice = d.route_for(second)
    entered, resume = threading.Event(), threading.Event()
    detach = gitops.checkout_detached

    def paused(path, sha):
        entered.set()
        assert resume.wait(10)
        detach(path, sha)

    monkeypatch.setattr(gitops, "checkout_detached", paused)
    with ThreadPoolExecutor(2) as workers:
        retire = workers.submit(mergequeue._retire_branch, pool.project, branch, "main")
        assert entered.wait(5)
        prepare = workers.submit(d.prepare, second)
        try:
            prepare.result(1)
        except TimeoutError:
            pass
        finally:
            resume.set()
        retire.result()
        expected = prepare.result().branch
        assert gitops.current_branch(d.slot_path(first.slot)) == expected


def test_external_branch_is_not_taken_or_retired(pool: Harness) -> None:
    from forge import gitops, mergequeue
    from forge.dispatcher import PrepareError

    from conftest import git

    cfg = pool.project.cfg
    folder = cfg.primary.parent / "personal"
    git(cfg.primary, "worktree", "add", "-b", "personal", str(folder), "main")
    mergequeue._retire_branch(pool.project, "personal", "main")
    assert gitops.current_branch(folder) == "personal"
    d = pool.dispatcher()
    b = pool.bead(metadata={"forge.branch": "personal"})
    job = Job("code", "coder", b, "standard", slot="coder-1")
    job.choice = d.route_for(job)
    with pytest.raises(PrepareError):
        d.prepare(job)
    assert gitops.current_branch(folder) == "personal"


@pytest.mark.parametrize("dynamic", ["true", "false"])
def test_new_configured_reviewer_never_cleans_a_developer_checkout(
    repo: Path, engines: FakeEngines, dynamic: str
) -> None:
    from forge import gitops
    from forge.dispatcher import PrepareError

    from conftest import git

    h = harness_with(
        repo, engines, "", replace=("coder = 2", f"coder = 2\nreviewer = 2\ndynamic = {dynamic}")
    )
    d = h.dispatcher()
    b = h.bead()
    tree = d.slot_path("review-2")
    git(repo, "worktree", "add", "-b", "personal", str(tree), "main")
    (tree / "scratch.txt").write_text("mine")
    h.project.store.set_bead_state(b.id, head=gitops.head(repo))
    job = Job("review", "reviewer", b, "standard", slot="review-2")
    job.choice = d.route_for(job)
    with pytest.raises(PrepareError):
        d.prepare(job)
    assert (tree / "scratch.txt").read_text() == "mine"
    assert gitops.current_branch(tree) == "personal"


def test_skip_unavailable_slot_without_charging_queued_tasks(pool: Harness) -> None:
    from conftest import git

    d = pool.dispatcher()
    git(
        pool.project.cfg.primary,
        "worktree",
        "add",
        "-b",
        "personal",
        str(d.slot_path("coder-2")),
        "main",
    )
    tasks = [pool.bead(f"Task {n}") for n in range(4)]
    assert [r["slot"] for r in d.preview()] == ["coder-1", "coder-3", "", ""]
    pool.engines.plan({"match": {"role": "coder"}, "steps": [{"sleep": 1.5}, *code()]})
    d.acquire_lock()
    try:
        assert d.tick() == 2
        assert set(d.running) == {"coder-1", "coder-3"}
        assert not any(pool.show(b.id).loop == "parked" for b in tasks)
    finally:
        d.shutdown()


def test_pending_pr_retains_its_write_reservation(pool: Harness) -> None:
    meta = {"forge.branch": "feat/together", "forge.writes": '["one.txt"]'}
    pending = pool.bead(
        "Pending PR", labels=["tier:standard", "loop:merge"], assignee="sam", metadata=meta
    )
    new = pool.bead("New task", metadata=meta)
    rows = {r["bead"]: r for r in pool.dispatcher().preview()}
    assert not rows[new.id]["slot"] and pending.id in rows[new.id]["wait"]


def test_merged_dependency_must_arrive_on_local_base_before_dispatch(pool: Harness) -> None:
    from forge.beads import Update

    from conftest import commit_file, git

    repo = pool.project.cfg.primary
    first = pool.bead("Upstream")
    next_task = pool.bead("Integrate", blocked_by=[first.id])
    git(repo, "checkout", "-b", "merged-remotely")
    sha = commit_file(repo, "upstream.txt", "input needed")
    git(repo, "checkout", "main")
    pool.project.tracker.update(first.id, Update(status="closed", add_labels=("loop:done",)))
    pool.project.store.set_bead_state(first.id, merged_sha=sha)
    row = pool.dispatcher().preview()[0]
    assert row["slot"] == "" and first.id in row["wait"]
    pool.run()
    assert not pool.sessions()
    git(repo, "merge", "--ff-only", "merged-remotely")
    pool.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    pool.run()
    assert pool.project.store.bead_state(next_task.id)["integration_inputs"] == {first.id: sha}
    assert pool.sessions()[-1]["review_type"] == "integration"
