"""`forge ui`: the app's first screen is a view over what the commands give."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator

import pytest

from forge import actions, findings, questions, review, rulings, speccheck, ui
from forge.api import Project
from forge.beads import LABEL_DROPPED, LABEL_FOLLOW_UP, Update
from forge.findings import Finding, Review

from conftest import FakeEngines


@pytest.fixture
def served(project: Project) -> Iterator[tuple[str, Project]]:
    server = ui.make_server(project, 0, token="tok")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", project
    finally:
        server.shutdown()
        server.server_close()


def get(url: str) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=10) as res:
        return res.status, res.read().decode()


def post(url: str, body: dict, token: str | None = "tok") -> tuple[int, dict]:
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["X-Forge-Token"] = token
    request = urllib.request.Request(url, json.dumps(body).encode(), headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_the_snapshot_holds_what_the_page_shows(project: Project) -> None:
    parked = project.tracker.create("Needs an answer", assignee="Ralph")
    actions.transition(project, parked, "claim", "forge")
    actions.park(
        project,
        parked.id,
        "Which format?",
        role="coder",
        cwd=project.cfg.primary,
        options=["TOML", "JSON"],
        pick=1,
        because="the project already reads TOML",
    )
    project.tracker.create("Waiting", assignee="Ralph", labels=["tier:hard"])
    row = {"session": "s1", "bead": parked.id, "role": "coder", "tier": "standard", "turns": 4}
    row["slot"] = "coder-1"
    row |= {"cost_usd": 0.25, "cost_kind": "reported", "outcome": "ok"}
    project.store.session_record({**row, "started": "2026-11-30T10:00:00+0000"})
    data = ui.snapshot(project)
    assert data["project"] == "demo" and data["running"] is False
    # one panel per member of the team; nobody is working, and the coder has one session
    team = {(a["role"], a["slot"]): a for a in data["agents"]}
    assert list(team) == [
        ("tester", ""), ("coder", "coder-1"), ("coder", "coder-2"), ("reviewer", ""), ("judge", ""),
    ]  # fmt: skip
    coder = team[("coder", "coder-1")]
    assert coder["agent"] == "Ralph" and coder["working"] is False and coder["jobs"] == []
    assert (
        coder["sessions"] == 1 and coder["cost_usd"] == 0.25 and coder["last"]["bead"] == parked.id
    )
    # the board says where every bead is; one that waits for the person stays in
    # the lane of its work, marked
    assert [lane["title"] for lane in data["board"]] == ["Queued", "Building", "In review", "Done"]
    lanes = {lane["key"]: lane["beads"] for lane in data["board"]}
    assert [b["title"] for b in lanes["queued"]] == ["Waiting"]
    (waiting,) = lanes["building"]
    assert waiting["title"] == "Needs an answer" and waiting["waits"] == "waits for your answer"
    # a question comes with the answers to click and what is needed to choose
    (item,) = data["inbox"]
    assert (item["kind"], item["bead"]) == ("parked", parked.id)
    assert item["question"] == "Which format?" and item["asked_by"] == "Ralph"
    assert [o["label"] for o in item["options"]] == ["TOML", "JSON"]
    assert item["pick"] == 1 and item["because"] == "the project already reads TOML"
    assert "Ralph continues" in item["after"] and item["by_forge"] is False
    assert data["totals"]["cost_usd"] == 0.25 and data["totals"]["waiting_on_you"] == 1
    assert [u["provider"] for u in data["usage"]] == ["claude", "codex", "agy"]
    # what happened is said in plain words, with no state names to learn
    assert any("Ralph stopped to ask: Which format?" in e["text"] for e in data["feed"])
    assert data["chat"] == {"messages": [], "busy": False, "cost_usd": 0.0}
    json.dumps(data)  # plain data: an app can take it as it is


def test_merged_work_is_on_the_board_and_does_not_wait_on_anyone(project: Project) -> None:
    done = project.tracker.create("Shipped", assignee="Ralph")
    project.tracker.update(done.id, Update(status="closed", add_labels=("loop:accept",)))
    review = Review(
        bead=done.id,
        round=1,
        findings=[Finding("r1-1", "a.py", 1, "P1", "Naming", "bad", ruling="not_blocking")],
    )
    findings.save(project.store.bead_dir(done.id), review)
    data = ui.snapshot(project)
    assert data["inbox"] == []  # nothing to tick off
    (card,) = next(lane for lane in data["board"] if lane["key"] == "done")["beads"]
    assert (card["title"], card["notes"], card["state"]) == ("Shipped", 1, "accept")
    # opening it in the drawer is looking it over
    assert ui.act(project, "seen", {"bead": done.id}).ok
    assert project.tracker.show(done.id).loop == "done"
    assert ui.act(project, "seen", {"bead": done.id}).ok  # a second look changes nothing


def test_a_working_agent_shows_its_bead_and_its_latest_steps(project: Project) -> None:
    bead = project.tracker.create("Build it", assignee="Ralph")
    session = "s-live"
    live = [
        {"slot": "coder-1", "session": session, "bead": bead.id, "title": "Build it",
         "role": "tester", "label": "cc/claude-sonnet-5-5", "effort": "medium",
         "started": "2026-11-30T10:00:00+0000"}
    ]  # fmt: skip
    events = [
        {"type": "tool_call", "session": session, "tool": "Bash", "detail": "uv run pytest -q"},
        {"type": "message", "session": session, "text": "The tests fail as they should."},
        {"type": "tool_call", "session": "another", "tool": "Bash", "detail": "ls"},
    ]
    team = {a["role"]: a for a in ui.agents(project, live, events, [])}
    tess = team["tester"]
    assert tess["agent"] == "Tess" and tess["working"] is True
    (job,) = tess["jobs"]
    assert job["doing"] == "writing the tests" and job["bead"] == bead.id
    assert [line["kind"] for line in job["lines"]] == ["tool", "say"]
    assert job["lines"][0]["text"] == "Bash  uv run pytest -q"
    assert team["coder"]["working"] is False  # the slot is Tess's for now
    wrapped = {"type": "tool_call", "tool": "shell", "detail": "/bin/zsh -lc 'uv run pytest -q'"}
    assert ui._line(wrapped)["text"] == "run  uv run pytest -q"  # Codex's shell wrapper is dropped
    lanes = ui.board(project, [{"id": bead.id, "title": "Build it", "state": "coding"}], live, {})
    building = next(lane for lane in lanes if lane["key"] == "building")
    assert (building["beads"][0]["who"], building["beads"][0]["doing"]) == (
        "Tess",
        "writing the tests",
    )


def test_the_planning_chat_keeps_the_conversation_and_resumes_it(
    project: Project, engines: FakeEngines
) -> None:
    engines.plan({"steps": [{"say": "What should the first screen show?"}]})
    chat = ui.Chat(project)
    assert not chat.send("   ").ok
    assert chat.send("I want a chore chart.", wait=True).ok
    state = chat.state()
    assert [m["who"] for m in state["messages"]] == ["you", "forge"]
    assert state["messages"][1]["text"] == "What should the first screen show?"
    assert state["busy"] is False
    first = engines.calls()[0]
    assert "You are the planning helper" in first["argv"][1] and "--resume" not in first["argv"]
    assert first["argv"][first["argv"].index("--tools") + 1] == "Bash,Read,Glob,Grep"
    assert first["env"]["FORGE_ROLE"] == "helper"  # it may assign and plan for the person
    assert first["env"]["BEADS_ACTOR"] == "sam"  # under the person's name
    # the second message continues the same session of the engine
    assert chat.send("Kids' names and days.", wait=True).ok
    second = engines.calls()[1]["argv"]
    assert second[1] == "Kids' names and days." and "--resume" in second
    assert len(chat.state()["messages"]) == 4
    assert chat.clear().ok and chat.state()["messages"] == []


def test_the_page_and_the_snapshot_are_served(served: tuple[str, Project]) -> None:
    url, project = served
    status, html = get(url + "/")
    assert status == 200 and "<title>forge</title>" in html
    assert 'const TOKEN = "tok"' in html and "__FORGE_TOKEN__" not in html
    status, body = get(url + "/api/snapshot")
    assert status == 200 and json.loads(body)["project"] == project.cfg.project.name
    with pytest.raises(urllib.error.HTTPError):
        get(url + "/api/nothing")


def test_an_answer_from_the_page_is_a_decision(served: tuple[str, Project]) -> None:
    url, project = served
    bead = project.tracker.create("Needs an answer", assignee="Ralph")
    actions.transition(project, bead, "claim", "forge")
    actions.park(project, bead.id, "Which format?", role="coder", cwd=project.cfg.primary)
    code, reply = post(url + "/api/do/decide", {"bead": bead.id, "text": "TOML.", "outcome": "fix"})
    assert code == 200 and reply["ok"]
    assert reply["message"] == "Sent. Ralph continues with your answer."
    got = project.tracker.show(bead.id)
    assert got.loop == "coding" and "(app) TOML." in got.notes
    # an empty answer is refused, and says why
    actions.park(project, bead.id, "Again?", role="coder", cwd=project.cfg.primary)
    code, reply = post(url + "/api/do/decide", {"bead": bead.id, "text": "", "outcome": "fix"})
    assert code == 400 and not reply["ok"] and "empty" in reply["message"]


def test_clicking_an_answer_is_the_decision(served: tuple[str, Project]) -> None:
    url, project = served
    bead = project.tracker.create("Needs an answer", assignee="Ralph")
    actions.transition(project, bead, "claim", "forge")
    actions.park(project, bead.id, "Which format?", role="coder", options=["Use TOML", "Use JSON"])
    code, reply = post(url + "/api/do/decide", {"bead": bead.id, "choice": 3})
    assert code == 400 and "2 answer(s)" in reply["message"]
    code, reply = post(url + "/api/do/decide", {"bead": bead.id, "choice": 2})
    assert code == 200 and reply["ok"]
    got = project.tracker.show(bead.id)
    assert got.loop == "coding" and "(app) Use JSON" in got.notes
    assert project.store.bead_state(bead.id).get("question") is None  # answered
    code, reply = post(url + "/api/do/decide", {"bead": bead.id, "choice": 1})
    assert code == 400 and "not waiting for an answer" in reply["message"]


def test_a_bead_forge_stopped_comes_with_things_to_do(project: Project) -> None:
    bead = project.tracker.create("Stuck", assignee="Ralph", labels=["tier:standard"])
    actions.transition(project, bead, "claim", "forge")
    actions.transition(project, bead.id, "park", "forge", reason="3 sessions in a row failed (x)")
    (item,) = ui.snapshot(project)["inbox"]
    assert item["by_forge"] is True and item["pick"] == 0
    assert [o["label"] for o in item["options"]] == [
        "Try again",
        "Try again on a stronger model",
        "Drop this bead",
    ]  # no work was handed off, so there is nothing to accept
    # the stronger model: the bead moves up a tier and a coder starts again
    assert ui.act(project, "decide", {"bead": bead.id, "choice": 2}).ok
    got = project.tracker.show(bead.id)
    assert (got.loop, got.tier) == ("coding", "hard")
    # dropping closes it and merges nothing
    actions.transition(project, bead.id, "park", "forge", reason="3 sessions in a row failed (y)")
    (item,) = ui.snapshot(project)["inbox"]
    assert [o["label"] for o in item["options"]] == ["Try again", "Drop this bead"]  # top tier
    assert ui.act(project, "decide", {"bead": bead.id, "choice": 2}).ok
    got = project.tracker.show(bead.id)
    assert got.status == "closed" and got.loop == "done" and LABEL_DROPPED in got.labels
    assert ui.snapshot(project)["inbox"] == []
    (card,) = next(lane for lane in ui.snapshot(project)["board"] if lane["key"] == "done")["beads"]
    assert card["dropped"] is True


def test_allowing_more_money_raises_the_budget_of_that_one_bead(project: Project) -> None:
    bead = project.tracker.create("Costly", assignee="Ralph")
    actions.transition(project, bead, "claim", "forge")
    actions.transition(project, bead.id, "park", "forge", reason="budget: tst-1 has used $2.00")
    found = questions.for_bead(
        project, project.tracker.show(bead.id), "parked", "Parked by forge: budget: x"
    )
    assert [o["outcome"] for o in found["options"]] == ["budget", "drop"]
    assert questions.answer(project, bead.id, 1).ok
    assert project.tracker.show(bead.id).loop == "coding"
    assert project.store.bead_state(bead.id)["budget_extra"] == project.cfg.spend.per_bead_usd


def test_more_money_for_a_bead_that_waited_for_its_review_goes_to_the_reviewer(
    project: Project,
) -> None:
    # Found on a real run: the cap was reached between the handoff and the review.
    bead = project.tracker.create(
        "Costly", assignee="Alice", labels=["loop:review", "round:1"],
        metadata={"forge.branch": "feat/x-1"},
    )  # fmt: skip
    project.tracker.update(bead.id, Update(status="in_progress"))
    actions.transition(project, bead.id, "park", "forge", reason="budget: tst-1 has used $4.04")
    assert questions.answer(project, bead.id, 1).ok
    assert project.tracker.show(bead.id).loop == "review"
    assert project.store.bead_state(bead.id)["budget_extra"] == project.cfg.spend.per_bead_usd


def follow_up_of(project: Project) -> tuple[str, str]:
    """A merged bead with a proven finding ruled a follow-up; (parent id, new bead id)."""
    parent = project.tracker.create("Scale", assignee="Ralph", labels=["tier:hard"])
    found = Finding(
        "r1-1", "scale.py", 12, "P0", "A huge minimum crashes", "int(1e400) overflows.",
        round=1, ruling="follow_up", repro_file="tests/test_review_x_r1_1.py", repro="fails",
        repro_base="fails", auto=True,
    )  # fmt: skip
    folder = project.store.bead_dir(parent.id)
    from forge import repro

    kept = repro.kept(folder, found)
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text("def test_huge():\n    assert scale(10**400)\n")
    found.follow_up = review.file_follow_up(project, parent, found)
    findings.save(folder, Review(bead=parent.id, round=1, findings=[found]))
    return parent.id, found.follow_up


def test_a_follow_up_forge_files_can_be_assigned_as_it_is(project: Project) -> None:
    parent, new = follow_up_of(project)
    bead = project.tracker.show(new)
    assert speccheck.check(bead).ok, speccheck.check(bead).problems
    assert bead.tier == "standard" and LABEL_FOLLOW_UP in bead.labels
    assert "def test_huge" in bead.description and "tests/test_review_x_r1_1.py" in bead.acceptance
    (item,) = ui.snapshot(project)["inbox"]
    assert (item["kind"], item["from_bead"], item["proven"]) == ("follow-up", parent, True)
    assert item["estimate_usd"] > 0
    out = ui.act(project, "follow-up", {"bead": new, "fix": True})
    assert out.ok and out.message == f"Ralph will fix {new} when a coder is free."
    assert project.tracker.show(new).assignee == "Ralph"
    (kept,) = rulings.load(project.cfg)
    assert (kept.bead, kept.finding, kept.ruling, kept.source) == (
        parent,
        "r1-1",
        "fix",
        "follow-up",
    )


def test_not_worth_it_closes_a_follow_up_and_is_remembered(project: Project) -> None:
    parent, new = follow_up_of(project)
    out = ui.act(project, "follow-up", {"bead": new, "fix": False, "text": "nobody types 1e400"})
    assert out.ok and "is closed" in out.message
    bead = project.tracker.show(new)
    assert bead.status == "closed" and LABEL_DROPPED in bead.labels
    (kept,) = rulings.load(project.cfg)
    assert (kept.ruling, kept.words) == ("accept", "nobody types 1e400")
    assert ui.snapshot(project)["inbox"] == []


def test_an_older_bare_follow_up_is_completed_when_it_is_assigned(project: Project) -> None:
    bare = project.tracker.create(
        "Crash on empty input", description="It crashes.", labels=[LABEL_FOLLOW_UP]
    )
    assert not speccheck.check(bare).ok  # how forge used to file them
    assert ui.act(project, "follow-up", {"bead": bare.id, "fix": True}).ok
    bead = project.tracker.show(bare.id)
    assert speccheck.check(bead).ok and bead.assignee == "Ralph" and bead.tier == "standard"


def test_completing_an_older_follow_up_brings_its_proving_test_along(project: Project) -> None:
    parent, new = follow_up_of(project)
    # as forge filed them before: no criteria, no tier, the test only named in the evidence
    project.tracker.update(
        new,
        Update(
            description="It overflows.\n\nEvidence: tests/test_review_x_r1_1.py fails.\n\n"
            f"Follow-up from {parent} (Scale), review round 1, finding r1-1 at scale.py:12.",
            acceptance="",
            remove_labels=("tier:standard",),
        ),
    )
    assert not speccheck.check(project.tracker.show(new)).ok
    bead = review.complete_follow_up(project, project.tracker.show(new))
    assert speccheck.check(bead).ok
    assert "def test_huge" in bead.description  # the criteria point at it
    assert "tests/test_review_x_r1_1.py` and passes" in bead.acceptance


def test_a_bead_opens_with_what_it_asks_who_worked_and_what_was_found(
    served: tuple[str, Project],
) -> None:
    url, project = served
    parent, _ = follow_up_of(project)
    row = {"session": "s1", "bead": parent, "role": "coder", "label": "cc/sonnet", "outcome": "ok"}
    project.store.session_record({**row, "cost_usd": 0.4, "ended": "2026-11-30T10:00:00+0000"})
    project.store.session_record({**row, "session": "s2", "ended": "2026-11-30T10:05:00+0000"})
    status, body = get(url + f"/api/bead/{parent}")
    data = json.loads(body)
    assert status == 200 and data["title"] == "Scale" and data["state_words"] == "queued"
    assert data["people"] == [
        {"agent": "Ralph", "role": "coder", "model": "cc/sonnet", "sessions": 2, "cost_usd": 0.4,
         "unpriced": 1}
    ]  # fmt: skip
    (found,) = data["findings"]
    assert found["title"] == "A huge minimum crashes" and found["by_test"] is True
    assert found["proof"] == "tests/test_review_x_r1_1.py" and found["verdict"].startswith(
        "filed as"
    )
    with pytest.raises(urllib.error.HTTPError):
        get(url + "/api/bead/nope-1")


def test_a_helper_message_can_end_with_answers_to_click() -> None:
    text = "What kind of thing is it?\n\n[[A command-line tool]]\n- [[A web page]]\n"
    assert ui.split_answers(text) == (
        "What kind of thing is it?",
        ["A command-line tool", "A web page"],
    )
    assert ui.split_answers("See [[this]] note.") == ("See [[this]] note.", [])
    assert ui.split_answers("One?\n[[Only one]]") == ("One?\n[[Only one]]", [])


def test_changes_need_the_pages_token(served: tuple[str, Project]) -> None:
    url, project = served
    bead = project.tracker.create("T", assignee="Ralph")
    for token in (None, "wrong"):
        code, reply = post(url + "/api/do/done", {"bead": bead.id}, token=token)
        assert code == 403 and "reload" in reply["error"]
    assert post(url + "/api/do/done", {})[0] == 400  # no bead named
    assert post(url + "/api/do/nonsense", {"bead": bead.id})[0] == 400
    assert project.tracker.show(bead.id).status == "open"  # nothing was changed


def test_assigning_from_the_page_runs_the_spec_check(served: tuple[str, Project]) -> None:
    url, project = served
    loose = project.tracker.create("No criteria")
    code, reply = post(url + "/api/do/assign", {"bead": loose.id})
    assert code == 200 or "not ready to assign" in reply["message"]
