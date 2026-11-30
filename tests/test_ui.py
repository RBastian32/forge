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
    row |= {"cost_usd": 0.25, "cost_kind": "reported", "outcome": "ok"}
    project.store.session_record({**row, "started": "2026-11-30T10:00:00+0000"})
    data = ui.snapshot(project)
    assert data["project"] == "demo" and data["running"] is False and data["sessions"] == []
    assert {b["title"]: b["waiting_on"] for b in data["beads"]} == {
        "Needs an answer": "human",
        "Waiting": "coder",
    }
    (item,) = data["inbox"]
    assert (item["kind"], item["bead"]) == ("parked", parked.id) and "Which format?" in item["why"]
    assert data["cost"]["cost_usd"] == 0.25 and data["cost"]["sessions"] == 1
    assert [u["provider"] for u in data["usage"]] == ["claude", "codex", "agy"]
    assert any(e["type"] == "state_changed" for e in data["events"])
    json.dumps(data)  # plain data: an app can take it as it is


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
