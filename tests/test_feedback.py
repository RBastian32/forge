"""Voluntary, local project feedback. All projects and logs here are fictional."""

import json
import shutil
from pathlib import Path

import pytest
from test_app import get, post, served  # noqa: F401
from test_visual import browser

from forge import ui

RATING = dict(
    kind="Fix",
    done="Yes",
    first="No",
    outcome="Used after fixes",
    obstacle="Wrong result",
    minutes=0,
    followup="Unknown",
)


def ask(project, verb, **extra):
    return ui.act(project, "feedback", dict(verb=verb, **extra))


def test_feedback_is_off_and_project_scoped(project, tmp_path):
    from forge.api import Project

    from conftest import make_repo

    off = ask(project, "status")
    assert off.ok and off.data == {"enabled": False}
    assert not ask(project, "save", rating=RATING).ok
    assert not ask(project, "enable").ok
    assert not (Path.home() / ".forge" / "feedback").exists()
    start = ask(project, "enable", confirm=True)
    assert start.ok and start.data["enabled"]
    assert ask(Project.open(make_repo(tmp_path / "other")), "status").data == off.data
    assert ask(Project.open(project.cfg.primary), "status").data == start.data
    assert not ask(project, "clear", revision=start.data["revision"]).ok
    assert ask(project, "clear", revision=start.data["revision"], confirm=True).ok
    assert ask(project, "status").data == off.data
    assert not list((Path.home() / ".forge" / "feedback").glob("*.json"))


def test_report_scope_privacy_and_counts(project):
    secret = "PRIVATE-PATH-XYZ"
    store = project.store
    store.session_record(dict(outcome="timeout", log=secret))
    store.event("state_changed", action="return", bead=secret)
    start = ask(project, "enable", confirm=True)
    assert start.ok
    for outcome in ["ok", "timeout", "crash", "limit", secret]:
        store.session_record(dict(outcome=outcome, model=secret, bead=secret, log=secret))
    store.event("state_changed", action="return", bead=secret, reason=secret)
    store.event("message", text=secret)
    saved = ask(project, "save", rating=RATING, revision=start.data["revision"])
    assert saved.ok
    assert not ask(project, "save", rating=RATING, revision=start.data["revision"]).ok
    other = dict(RATING, first="Untested", outcome="Abandoned", minutes=None)
    final = ask(project, "save", rating=other, revision=saved.data["revision"])
    assert final.ok
    report = final.data["report"]
    for expected in [
        "Goals rated  2",
        "Worked first try  0/1",
        "Failed after Forge said done  1/1",
        "Used after fixes  1",
        "Abandoned  1",
        "Wrong result  2",
        "Average active minutes  0.0",
        "Needed another fix within 48h  0/0",
        "Sessions  5",
        "Timeouts  1",
        "Crashes  1",
        "Rate limits  1",
        "Other outcomes  1",
        "Review returns  1",
    ]:
        assert expected in report
    assert secret not in json.dumps(final.data)
    assert all(word not in report for word in [str(Path.home()), "demo", final.data["revision"]])
    assert ask(project, "status").data == final.data
    assert not ask(project, "clear", revision=saved.data["revision"], confirm=True).ok
    updated = ask(
        project,
        "save",
        index=0,
        rating=dict(RATING, followup="Yes"),
        revision=final.data["revision"],
    )
    assert "Needed another fix within 48h  1/1" in updated.data["report"]
    removed = ask(project, "remove", index=0, revision=updated.data["revision"])
    assert removed.data["ratings"] == [other]
    assert "Failed after Forge said done  0/0" in removed.data["report"]
    assert ask(project, "clear", confirm=True, revision=removed.data["revision"]).ok
    assert "Sessions  0" in ask(project, "enable", confirm=True).data["report"]


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "private text"},
        {"minutes": -1},
        {"minutes": True},
        {"first": []},
        {"prompt": "private text"},
        {"done": None},
    ],
)
def test_structured_fields_only(project, bad):
    start = ask(project, "enable", confirm=True)
    assert start.ok
    assert not ask(project, "save", rating=RATING | bad, revision=start.data["revision"]).ok
    assert ask(project, "status").data == start.data


def test_wrong_project_cannot_fall_back_to_default(served):  # noqa: F811
    url, project = served
    endpoint = url + "/api/do/feedback"
    assert post(endpoint, dict(project="gone", verb="enable", confirm=True))[0] == 400
    assert post(endpoint, dict(project="demo", verb="status"))[1]["data"] == {"enabled": False}


def test_project_key_reassigned_while_feedback_is_open(served, tmp_path):  # noqa: F811
    from forge import registry
    from forge.api import Project

    from conftest import make_repo

    url, first = served
    other = Project.open(make_repo(tmp_path / "second"))
    registry.add(other.cfg.primary, "demo")
    snapshot = get(url + "/api/snapshot")
    body = dict(
        project=snapshot["key"], scope=snapshot.get("feedback_scope"), verb="enable", confirm=True
    )
    registry.remove(first.cfg.primary)
    assert post(url + "/api/do/feedback", body)[0] == 400
    assert ask(other, "status").data == {"enabled": False}


@pytest.mark.parametrize("desktop", [False, True])
def test_browser_reports_only_on_request(served, monkeypatch, desktop):  # noqa: F811
    browser()
    from playwright.sync_api import sync_playwright

    if desktop:
        monkeypatch.setenv("FORGE_DESKTOP", "1")
    url, project = served
    requests = []
    with sync_playwright() as pw:
        binary = shutil.which("google-chrome") or shutil.which("chromium")
        engine = pw.chromium.launch(
            channel=None if binary else "chrome", executable_path=binary, chromium_sandbox=True
        )
        page = engine.new_page()
        page.set_default_timeout(3000)
        page.on("request", lambda req: requests.append(req.url))
        page.goto(url)

        def click(name):
            page.get_by_role("button", name=name, exact=True).click()

        page.get_by_role("button", name="Feedback", exact=True).wait_for()
        assert not any("/feedback" in r for r in requests)
        click("Feedback")
        click("Enable for this project")
        page.get_by_label("Worked on the first try?").select_option(label="No")
        assert page.get_by_role("button", name="Review report").is_disabled()
        page.get_by_label("Did Forge say it was done?").select_option(label="Yes")
        page.get_by_label("Main obstacle").select_option(label="Wrong result")
        click("Save feedback")
        click("Review report")
        report = page.locator("#feedback-report").inner_text()
        assert "Failed after Forge said done  1/1" in report
        if desktop:
            assert not page.get_by_role("button", name="Download report").count()
            page.evaluate("""Object.defineProperty(navigator, 'clipboard', {
              value: {writeText: async text => { window.savedReport = text; }}
            })""")
            click("Copy report")
            assert page.evaluate("window.savedReport") == report
            page.evaluate("() => { navigator.clipboard.writeText = async () => {throw Error()} }")
            click("Copy report")
            page.get_by_text("Report selected. Use Copy to copy the text.").wait_for()
            assert page.evaluate("window.getSelection().toString()") == report
        else:
            with page.expect_download() as download:
                click("Download report")
            assert download.value.path().read_text() == report
        page.set_viewport_size({"width": 375, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.on("dialog", lambda dialog: dialog.accept())
        click("Turn off and delete")
        page.get_by_role("button", name="Enable for this project").wait_for()
        assert all(r.startswith(url + "/") or r.startswith("blob:") for r in requests)
        engine.close()


def test_interrupted_sessions_and_replaced_logs(project):
    path = project.store.sessions_path
    project.store.session_record({"outcome": "crash"})
    assert ask(project, "enable", confirm=True).ok
    project.store.session_record({"outcome": "interrupted"})
    assert "Interrupted  1" in ask(project, "status").data["report"]
    path.rename(path.with_suffix(".old"))
    project.store.session_record({"outcome": "timeout"})
    assert "Session counts unavailable" in ask(project, "status").data["report"]


def test_reusing_folder_name_does_not_reuse_consent(project):
    from forge.api import Project

    from conftest import make_repo

    folder = project.cfg.primary
    start = ask(project, "enable", confirm=True)
    assert ask(project, "save", rating=RATING, revision=start.data["revision"]).ok
    folder.rename(folder.with_name("original"))
    replacement = Project.open(make_repo(folder))
    replacement.store.session_record({"outcome": "timeout"})
    assert ask(replacement, "status").data == {"enabled": False}


@pytest.mark.parametrize("replace", [True, False])
def test_logs_created_after_enable_cannot_silently_lose_seen_counts(project, replace):
    store = project.store
    assert ask(project, "enable", confirm=True).ok
    store.session_record({"outcome": "timeout", "note": "a longer entry"})
    store.event("state_changed", action="return")
    seen = ask(project, "status").data
    assert "Timeouts  1" in seen["report"] and "Review returns  1" in seen["report"]
    for path in (store.sessions_path, store.events_path):
        if replace:
            path.rename(path.with_suffix(".old"))
        else:
            path.write_bytes(b"")
    store.session_record({"outcome": "crash"})
    report = ask(project, "status").data["report"]
    assert "Session counts unavailable" in report
    assert "Review returns unavailable" in report
    assert ask(project, "clear", revision=seen["revision"], confirm=True).ok
