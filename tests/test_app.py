"""`forge app`: several projects on one screen, created and kept running from it."""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from setup_fakes import install

from forge import config as config_mod
from forge import registry, ui
from forge.api import Project, Result

from conftest import make_repo


@pytest.fixture
def served(project: Project) -> Iterator[tuple[str, Project]]:
    server = ui.make_server(project, 0, token="tok")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", project
    finally:
        server.shutdown()
        server.server_close()


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=10) as res:
        return json.loads(res.read())


def post(url: str, body: dict) -> tuple[int, dict]:
    headers = {"Content-Type": "application/json", "X-Forge-Token": "tok"}
    request = urllib.request.Request(url, json.dumps(body).encode(), headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_projects_are_remembered_and_gone_ones_drop_out(tmp_path: Path) -> None:
    one, two = make_repo(tmp_path / "one"), make_repo(tmp_path / "two")
    registry.add(one, "Chore chart")
    registry.add(two, "Chore chart")  # the same name twice still gets its own key
    registry.add(one, "Chore chart")  # adding again changes nothing, the order included
    assert [(p["key"], Path(p["path"]).name) for p in registry.known()] == [
        ("chore-chart", "one"),
        ("chore-chart-2", "two"),
    ]
    (two / "forge.toml").unlink()
    assert [Path(p["path"]).name for p in registry.known()] == ["one"]
    registry.remove(one)
    assert registry.known() == []
    assert registry.path().parent == Path(os.environ["HOME"]) / ".forge"


def test_the_app_lists_its_projects_and_shows_the_one_asked_for(
    served: tuple[str, Project], tmp_path: Path, fake_bd: Path
) -> None:
    url, _ = served  # the fake bd answers for the project that is opened from its folder
    other = make_repo(tmp_path / "other")
    registry.add(other, "other")
    data = get(url + "/api/snapshot")
    assert data["key"] == "demo" and data["project"] == "demo"
    assert [(p["key"], p["running"]) for p in data["app"]["projects"]] == [
        ("demo", False),
        ("other", False),
    ]
    assert data["app"]["stale"] is False and data["app"]["run_stale"] is False
    # the other project is opened from its folder when it is asked for
    assert get(url + "/api/snapshot?p=other")["key"] == "other"
    # an unknown key falls back to the project the app was started in
    assert get(url + "/api/snapshot?p=nope")["project"] == "demo"


def test_with_no_project_the_app_says_so_and_can_still_create_one(tmp_path: Path) -> None:
    server = ui.make_server(None, 0, token="tok")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        data = get(url + "/api/snapshot")
        assert data["empty"] is True and data["app"]["projects"] == []
        code, reply = post(url + "/api/do/run", {"what": "start"})
        assert code == 400 and "no project yet" in reply["message"]
        code, reply = post(url + "/api/do/new-project", {"name": "../x"})
        assert code == 400 and "Give the project a name" in reply["message"]
    finally:
        server.shutdown()
        server.server_close()


def test_a_project_made_from_the_page_is_set_up_and_listed(
    fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(fake_bin)
    monkeypatch.setenv("FAKE_UV_LOG", str(tmp_path / "uv.log"))
    monkeypatch.setenv("FAKE_BD_LOG", str(tmp_path / "bd.log"))
    folder = tmp_path / "work" / "chore-chart"
    made = ui.new_project(
        {"name": "Chore chart", "folder": str(folder), "github": "off"}, human="sam"
    )
    assert made.ok, made.message
    cfg = config_mod.load(folder / "forge.toml")
    assert (cfg.project.name, cfg.project.bead_prefix, cfg.project.human) == (
        "chore-chart",
        "cc",
        "sam",
    )
    assert cfg.ship.mode == "local"  # forge merges on its own
    assert made.data["key"] == "chore-chart"
    assert [p["key"] for p in registry.known()] == ["chore-chart"]
    # asking again for the same folder changes nothing
    again = ui.new_project({"name": "Chore chart", "folder": str(folder)}, human="sam")
    assert again.ok and "already set up" in again.message
    # a folder with someone's files in it is left alone
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "notes.txt").write_text("mine")
    refused = ui.new_project({"name": "Busy", "folder": str(busy)}, human="sam")
    assert not refused.ok and "already holds files" in refused.message
    assert not ui.new_project({"name": "X", "folder": "relative/path"}).ok


def test_prefixes_come_from_the_name() -> None:
    assert ui._prefix("chore chart") == "cc"
    assert ui._prefix("gradebook") == "gra"
    assert ui._prefix("3d viewer") == "p3v"
    assert ui._prefix("...") == "fx"


def test_start_and_stop_are_remembered_so_the_app_can_keep_forge_running(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []

    class Popen:
        def __init__(self, argv: list[str], **kw: object) -> None:
            started.append(argv)

    monkeypatch.setattr(ui.subprocess, "Popen", Popen)
    monkeypatch.setattr(
        ui.subprocess, "run", lambda *a, **k: ui.subprocess.CompletedProcess(a, 0, "stopped", "")
    )
    assert ui.wanted(project) is False
    assert ui.run_control(project, "start").ok and ui.wanted(project) is True
    assert started[0][-3:] == ["run", "--project", str(project.cfg.primary)]
    # "keep" is the app starting it again by itself: it does not change the wish
    assert ui.run_control(project, "keep").ok and len(started) == 2 and ui.wanted(project)
    assert ui.run_control(project, "stop").ok and ui.wanted(project) is False
    assert not ui.run_control(project, "sideways").ok


def test_the_app_knows_when_forge_changed_under_it(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = ui.Hub(project)
    assert hub.about(project)["stale"] is False
    monkeypatch.setattr(ui, "code_stamp", lambda: hub.stamp + 60)
    about = hub.about(project)
    assert about["stale"] is True and about["run_stale"] is False  # nothing is running
    # a run that started before the change is on the old code too
    run = {"running": True, "pid": os.getpid(), "started": "2020-01-01T00:00:00+0000"}
    project.store.run_path.parent.mkdir(parents=True, exist_ok=True)
    project.store.run_path.write_text(json.dumps(run))
    assert hub.about(project)["run_stale"] is True


def test_the_setup_checks_are_served(
    served: tuple[str, Project], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, _ = served
    checks = [{"name": "tool git", "ok": True, "detail": "git", "fix": "", "required": True}]
    fake = Result(True, "", data={"checks": checks, "failed": 0, "warnings": 0})
    monkeypatch.setattr("forge.setup.doctor.doctor", lambda cfg, **kw: fake)
    data = get(url + "/api/setup")
    assert data["checks"] == checks and data["failed"] == 0
    # the result is kept, so the top bar can show a mark without running them again
    assert get(url + "/api/snapshot")["app"]["setup"]["failed"] == 0
