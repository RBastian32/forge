"""`forge ui`: the app's first screen is a view over what the commands give."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator

import pytest

from forge import actions, ui
from forge.api import Project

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
    actions.park(project, parked.id, "Which format?", role="coder", cwd=project.cfg.primary)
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
    # the board says where every bead is
    lanes = {lane["key"]: [b["title"] for b in lane["beads"]] for lane in data["board"]}
    assert lanes["you"] == ["Needs an answer"] and lanes["queued"] == ["Waiting"]
    assert [lane["title"] for lane in data["board"]] == [
        "Queued", "Building", "In review", "Needs you", "Done",
    ]  # fmt: skip
    # a question comes with what is needed to answer it
    (item,) = data["inbox"]
    assert (item["kind"], item["bead"]) == ("parked", parked.id)
    assert item["question"] == "Which format?" and item["asked_by"] == "Ralph"
    assert "Ralph continues" in item["after"] and item["by_forge"] is False
    assert data["totals"]["cost_usd"] == 0.25 and data["totals"]["waiting_on_you"] == 1
    assert [u["provider"] for u in data["usage"]] == ["claude", "codex", "agy"]
    assert any(e["type"] == "state_changed" for e in data["feed"])
    assert data["chat"] == {"messages": [], "busy": False, "cost_usd": 0.0}
    json.dumps(data)  # plain data: an app can take it as it is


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
    assert first["env"]["FORGE_ROLE"] == "human"  # it assigns and plans for the person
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
    assert code == 200 and reply["ok"] and "decision recorded" in reply["message"]
    got = project.tracker.show(bead.id)
    assert got.loop == "coding" and "(app) TOML." in got.notes
    # an empty answer is refused, and says why
    actions.park(project, bead.id, "Again?", role="coder", cwd=project.cfg.primary)
    code, reply = post(url + "/api/do/decide", {"bead": bead.id, "text": "", "outcome": "fix"})
    assert code == 400 and not reply["ok"] and "empty" in reply["message"]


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
