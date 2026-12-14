"""Experiments hold only their consumers, until a person records what happened."""

import io
import json
import sys

import pytest
from test_dispatcher import h as h  # noqa: F401
from test_planfile import task, write
from test_planner import child, epic, plan  # noqa: F401
from test_remote import hub as hub  # noqa: F401
from test_remote import pr as pr
from test_ui import served as served  # noqa: F401

from forge import actions, bench, brief, cli, inbox, lead, planfile, planner, ui
from forge.beads import Update

from conftest import git

TRY = "After sign-in, open a course and import one slide deck."
FINAL = "A repeat sync adds zero duplicates and keeps the confidence rating."
FACT = "Two nested modules were visible and one slide deck imported."


def example(tmp_path):
    return write(
        tmp_path,
        task("probe", prototype=TRY),
        task("calendar"),
        task("sync", depends_on=["probe"]),
        task("page", validation=FINAL, depends_on=["sync", "calendar"]),
    )


def merge(project, key, pr=False):
    project.tracker.update(
        key, Update(status="in_progress", add_labels=("loop:merge" if pr else "loop:merge-wait",))
    )
    actions.transition(project, key, "pr-merged" if pr else "merged", "forge")


def test_prototype_to_final_check(project, tmp_path):
    path = example(tmp_path)
    dry = planfile.apply(project, path, dry_run=True)
    assert dry.ok and TRY in dry.message and FINAL in dry.message
    assert not project.tracker.list()
    result = planfile.apply(project, path, assign=True)
    assert result.ok, result.message
    ids = result.data["created"]
    proto = ids["probe"]
    assert len(result.data["assigned"]) == 4
    assert {proto, ids["calendar"]} == project.tracker.ready_ids()
    assert not actions.verify(project, proto, FACT).ok
    assert TRY in brief.build(project, project.tracker.show(proto), brief.Context("coder"))
    merge(project, proto)
    assert project.tracker.show(proto).loop == "verify"
    assert project.tracker.ready_ids() == {ids["calendar"]}
    assert not actions.done(project, proto).ok
    assert not actions.verify(project, proto, "  ").ok
    assert actions.verify(project, proto, "No visible courses", failed=True).ok
    assert not planfile.apply(project, path, assign=True).data["created"]
    assert project.tracker.ready_ids() == {ids["calendar"]}
    waiting = inbox.collect(project)[0]
    assert TRY in waiting.why and "No visible courses" in waiting.why
    assert actions.verify(project, proto, FACT).ok
    assert not actions.verify(project, proto, "late failure", failed=True).ok
    assert project.tracker.ready_ids() == {ids["calendar"], ids["sync"]}
    assert FACT in brief.build(project, project.tracker.show(ids["sync"]), brief.Context("coder"))
    assert FACT not in brief.build(
        project, project.tracker.show(ids["calendar"]), brief.Context("coder")
    )
    for key in ["calendar", "sync"]:
        merge(project, ids[key])
        assert project.tracker.show(ids[key]).loop == "accept"
    merge(project, ids["page"], pr=True)
    assert project.tracker.show(ids["page"]).loop == "verify"
    assert actions.verify(project, ids["page"], "No duplicate, score retained").ok
    assert project.tracker.show(ids["page"]).status == "closed"


def test_studio_checkpoint_is_explicit(project, tmp_path):
    r = planfile.apply(project, example(tmp_path))
    assert r.ok, r.message
    key = r.data["created"]["probe"]
    merge(project, key)
    snap = ui.snapshot(project)
    assert any(i["kind"] == "verify" and TRY in i["why"] for i in snap["inbox"])
    assert any(b["id"] == key and b["waits"] for b in snap["board"][2]["beads"])
    assert ui.bead_detail(project, key).data["check"] == TRY
    assert ui.act(project, "seen", {"bead": key}).ok
    for value in [None, "yes", "failed", True]:
        assert not ui.act(project, "verify", {"bead": key, "text": FACT, "result": value}).ok
    assert ui.act(project, "verify", {"bead": key, "text": "no files", "result": "fail"}).ok
    assert project.tracker.show(key).loop == "verify"
    assert ui.act(project, "verify", {"bead": key, "text": FACT, "result": "pass"}).ok
    assert project.tracker.show(key).loop == "done"


@pytest.mark.parametrize(
    "bad", [{"prototype": "  "}, {"validation": True}, {"prototype": TRY, "validation": FINAL}]
)
def test_invalid_does_not_partially_apply(project, tmp_path, bad):
    r = planfile.apply(project, write(tmp_path, task("first"), task("second", **bad)))
    assert not r.ok and not project.tracker.list()


def test_cannot_change_or_drop_a_needed_prototype(project, tmp_path):
    r = planfile.apply(project, example(tmp_path))
    assert r.ok
    assert not actions.drop(project, r.data["created"]["probe"]).ok
    changed = write(tmp_path, task("probe"), task("more", depends_on=["probe"]))
    assert not planfile.apply(project, changed, assign=True).ok
    assert len(project.tracker.list()) == 4


def test_epic_pieces_wait_for_real_check(project, epic, repo):  # noqa: F811
    assert planner.request(project, epic.id).ok
    draft = plan(child("reader", prototype=TRY), child("sync", depends_on=["reader"]))
    assert planner.submit(project, epic.id, draft).ok
    assert planner.conclude(project, project.tracker.show(epic.id)) == "plan-review"
    assert TRY in planner.show(project, epic.id).message
    git(repo, "branch", f"epic/{epic.id}", "main")
    ids = planner.approve(project, epic.id).data["children"]
    merge(project, ids["reader"])
    assert ids["sync"] not in project.tracker.ready_ids()
    assert not planner.ready_to_integrate(project, epic)
    assert actions.verify(project, ids["reader"], FACT).ok
    assert ids["sync"] in project.tracker.ready_ids()


def test_studio_plan_via_stdin_and_human_verification(project, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_project", lambda args: project)
    monkeypatch.setenv("FORGE_ROLE", "helper")
    monkeypatch.setenv("FORGE_SESSION", "chat")
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps({"name": "app", "tasks": [task("reader", prototype=TRY)]})),
    )
    assert cli.main(["plan", "apply", "-"]) == 0
    key = project.tracker.list()[0].id
    merge(project, key)
    assert cli.main(["verify", key, FACT]) != 0
    monkeypatch.delenv("FORGE_ROLE")
    monkeypatch.delenv("FORGE_SESSION")
    assert cli.main(["verify", key, FACT]) == 0


def test_discover_before_creation(project, tmp_path, monkeypatch, capsys):
    path = write(tmp_path, task("reader"), task("calendar"))
    old = path.read_bytes()
    monkeypatch.setattr(cli, "_project", lambda args: project)

    def ask(cfg, route, role, prompt, **kw):
        assert "reader" in prompt and "calendar" in prompt and "prototype" in prompt
        assert kw["max_usd"] <= 3
        return {"problems": [{"bead": "reader", "problem": "No live evidence", "fix": TRY}]}, 0.1

    monkeypatch.setattr(bench, "ask", ask)
    assert cli.main(["plan", "discover", str(path)]) == 0
    assert TRY in capsys.readouterr().out
    assert not project.tracker.list() and old == path.read_bytes()
    assert "prototype" in lead.CHECK_PROMPT and "prototype" in ui.HELPER_INTRO


def test_real_merge_across_dispatcher_restarts(h, tmp_path):
    from test_dispatcher import full_plan

    p = h.project
    path = write(
        tmp_path, task("probe", prototype=TRY), task("sync", depends_on=["probe"], validation=FINAL)
    )
    ids = planfile.apply(p, path, assign=True).data["created"]
    full_plan(h)
    h.run(merge=True)
    assert h.show(ids["probe"]).loop == "verify", h.log()
    assert not h.show(ids["sync"]).loop
    assert actions.verify(p, ids["probe"], FACT).ok
    h.run(merge=True)
    assert h.show(ids["sync"]).loop == "verify", h.log()
    assert any(FACT in c["argv"][1] for c in h.engines.calls() if c["bead"] == ids["sync"])


def test_manual_close_does_not_mean_pass(h, tmp_path):
    ids = planfile.apply(h.project, example(tmp_path), assign=True).data["created"]
    h.project.tracker.update(ids["probe"], Update(status="closed"))
    d = h.dispatcher()
    job = d.job_for(h.show(ids["sync"]), h.project.tracker.ready_ids())
    assert job is None or d.integration_wait(job)


def test_browser_verification(served, tmp_path):
    import shutil

    from test_visual import browser

    browser()
    from playwright.sync_api import expect, sync_playwright

    url, p = served
    key = planfile.apply(p, example(tmp_path)).data["created"]["probe"]
    merge(p, key)
    with sync_playwright() as pw:
        binary = shutil.which("google-chrome") or shutil.which("chromium")
        engine = pw.chromium.launch(
            channel=None if binary else "chrome", executable_path=binary, chromium_sandbox=True
        )
        page = engine.new_page()
        page.set_default_timeout(4000)
        page.goto(url)
        page.get_by_role("button", name=key, exact=True).first.click()
        box = page.get_by_label("What did you observe?")
        box.fill("No slides yet")
        page.get_by_role("button", name="Keep waiting").click()
        expect(page.locator("#drawer")).to_be_hidden()
        assert p.tracker.show(key).loop == "verify"
        page.get_by_role("button", name=key, exact=True).first.click()
        expect(page.get_by_role("button", name="Send back for changes")).to_be_visible()
        box.fill(FACT)
        page.get_by_role("button", name="Record pass").click()
        expect(page.locator("#drawer")).to_be_hidden()
        assert p.tracker.show(key).loop == "done"
        engine.close()


def test_lead_reuses_observations_instead_of_repeating_discovery(project, tmp_path, monkeypatch):
    path = example(tmp_path)
    key = planfile.apply(project, path).data["created"]["probe"]
    merge(project, key)
    assert actions.verify(project, key, FACT).ok
    prompts = []

    def ask(cfg, route, role, prompt, **kw):
        prompts.append(prompt)
        return {"problems": []}, None

    monkeypatch.setattr(bench, "ask", ask)
    lead.check_specs(project)
    assert planfile.discover(project, path).ok
    assert len(prompts) == 2 and all(FACT in s for s in prompts)


def test_strict_planner_schema_preserves_ordinary_pieces():
    schema = planner.PLAN_SCHEMA["properties"]["children"]["items"]
    assert set(schema["required"]) == set(schema["properties"])
    assert (
        planner.validate(
            plan(
                child("a", prototype=None, validation=None),
                child("b", prototype=TRY, validation=None),
            )
        )["children"][1]["prototype"]
        == TRY
    )


def test_an_unverified_close_cannot_appear_to_be_a_ready_plan(project, tmp_path):
    path = example(tmp_path)
    k = planfile.apply(project, path).data["created"]["probe"]
    project.tracker.update(k, Update(status="closed"))
    r = planfile.apply(project, path, assign=True)
    assert not r.ok and "observation" in r.message


@pytest.mark.realbd
def test_real_tracker_holds_after_merge_and_then_releases(project, tmp_path):
    import subprocess

    from forge.beads import BdTracker

    from conftest import REAL_BD

    if not REAL_BD:
        pytest.skip("bd missing")
    root = tmp_path / "tracker"
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    subprocess.run([REAL_BD, "init", "--prefix", "tst"], cwd=root, check=True, capture_output=True)
    project.tracker = BdTracker(root, bd=REAL_BD, actor="forge-test")
    path = example(tmp_path)
    ids = planfile.apply(project, path, assign=True).data["created"]
    merge(project, ids["probe"])
    assert project.tracker.ready_ids() == {ids["calendar"]}
    assert actions.verify(project, ids["probe"], "Empty sidebar", failed=True).ok
    assert project.tracker.ready_ids() == {ids["calendar"]}
    assert actions.verify(project, ids["probe"], FACT).ok
    assert project.tracker.ready_ids() == {ids["calendar"], ids["sync"]}
    assert FACT in brief.build(project, project.tracker.show(ids["sync"]), brief.Context("coder"))


def test_epic_final_check_cannot_be_skipped_by_closing_in_bd(project, epic, repo):  # noqa: F811
    assert planner.request(project, epic.id).ok
    draft = plan(child("reader"), child("sync", depends_on=["reader"], validation=FINAL))
    assert planner.submit(project, epic.id, draft).ok
    assert planner.conclude(project, project.tracker.show(epic.id)) == "plan-review"
    git(repo, "branch", f"epic/{epic.id}", "main")
    ids = planner.approve(project, epic.id).data["children"]
    for k in ["reader", "sync"]:
        merge(project, ids[k])
        project.store.set_bead_state(ids[k], merged_sha="1234")
    project.tracker.update(ids["sync"], Update(status="closed"))
    assert not planner.ready_to_integrate(project, epic)
    assert "observation" in " ".join(planner.unmerged(project, epic))


def test_changed_checkpoint_cannot_silently_lose_consumer_context(project, tmp_path):
    path = write(tmp_path, task("reader", prototype=TRY))
    assert planfile.apply(project, path).ok
    revised = write(tmp_path, task("reader"), task("sync", depends_on=["reader"]))
    result = planfile.apply(project, revised)
    assert not result.ok and len(project.tracker.list()) == 1


def test_human_reminders_survive_merged_checkpoints(project, tmp_path):
    path = write(
        tmp_path,
        task("probe", prototype=TRY, acceptance=["probe(2) is 4", "LOOK: Readable at phone width"]),
    )
    key = planfile.apply(project, path).data["created"]["probe"]
    merge(project, key)
    assert ui.bead_detail(project, key).data["look"] == ["2. Readable at phone width"]
    assert "Readable at phone width" in inbox.collect(project)[0].why


def test_terminal_board_shows_pending_prototype(project, tmp_path, monkeypatch):
    from forge import board

    monkeypatch.setattr(board, "usage_rows", lambda *a: [])
    key = planfile.apply(project, example(tmp_path)).data["created"]["probe"]
    merge(project, key)
    snapshot = board.gather(project)
    assert any(i["id"] == key for i in snapshot["needs"])


def test_revision_after_failed_check_keeps_consumers_waiting(h, tmp_path):
    from test_dispatcher import code, review_with

    project = h.project
    ids = planfile.apply(
        project,
        write(tmp_path, task("probe", prototype=TRY), task("sync", depends_on=["probe"])),
        assign=True,
    ).data["created"]
    key = ids["probe"]
    for version in ("1", "2"):
        h.engines.plan(
            {"match": {"role": "coder"}, "steps": code("version.txt", version)},
            {"match": {"role": "reviewer"}, "steps": review_with()},
        )
        h.run(merge=True)
        assert h.show(key).loop == "verify", h.log()
        assert ids["sync"] not in project.tracker.ready_ids()
        assert git(project.cfg.primary, "show", "main:version.txt") == version
        if version == "1":
            assert actions.verify(project, key, "No slides", failed=True).ok
            assert ui.act(
                project,
                "decide",
                {"bead": key, "text": "Support nested modules.", "outcome": "fix"},
            ).ok
            assert h.show(key).loop == "coding"
    assert actions.verify(project, key, FACT).ok
    assert ids["sync"] in project.tracker.ready_ids()


def test_pr_retry_after_failed_check_uses_fresh_pull_request(pr, hub):
    from pathlib import Path

    from test_dispatcher import review_with
    from test_remote import coder_steps

    from forge import remote

    bead = pr.bead(metadata={"forge.checkpoint": "prototype", "forge.check": TRY})

    def run(text):
        pr.engines.plan(
            {"match": {"role": "coder"}, "steps": coder_steps(text)},
            {"match": {"role": "reviewer"}, "steps": review_with()},
        )
        pr.run()

    run("first")
    origin = Path(git(pr.project.cfg.primary, "remote", "get-url", "origin"))
    branch = pr.show(bead.id).metadata["forge.branch"]
    git(origin, "update-ref", "refs/heads/main", git(origin, "rev-parse", branch))
    hub.set(1, state="MERGED")
    d = pr.dispatcher(clock=lambda: 2_000_000_000.0)
    d.remote = remote.Remote(pr.project, "token-of-octo")
    d.acquire_lock()
    d.tick()
    d.shutdown()
    assert actions.verify(pr.project, bead.id, "No slides", failed=True).ok
    assert actions.decide(pr.project, bead.id, "Use nested modules", outcome="fix").ok
    run("second")
    assert pr.show(bead.id).loop == "merge"
    assert pr.project.store.bead_state(bead.id)["pr"] == 2
    assert hub.pr(2)["branch"] != branch
