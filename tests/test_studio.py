"""The preview editor works on a draft until the person accepts the change."""

import os
import shutil
import time
from pathlib import Path

import pytest
from test_preview import asset, status
from test_ui import post
from test_ui import served as served  # noqa: F401
from test_visual import browser


def site(project):
    directory = project.cfg.primary / "site"
    directory.mkdir()
    page = directory / "index.html"
    page.write_text('<!doctype html><button id="save">Save</button><p>Report</p>')
    return page


def call(base, verb, **options):
    code, response = post(base + "/api/do/studio", {"verb": verb, **options})
    assert code == 200, response
    return response["data"]


def request(url, **overrides):
    info = status(url)
    return (
        dict(
            source="main",
            url=info["url"],
            revision=info["revision"],
            selection=dict(tag="button", text="Save", selector="#save", path="/"),
            request="Change the text to Publish",
            engine="local",
        )
        | overrides
    )


def test_checked_draft_does_not_edit_until_approved_and_undo_is_guarded(served):
    url, project = served
    page = site(project)
    original = page.read_bytes()
    draft = call(url, "draft", **request(url))
    assert draft["passed"] and draft["file"] == "site/index.html"
    assert "Publish" in draft["diff"] and b"Publish" in asset(draft)[2]
    assert b">Save<" in asset(status(url))[2] and page.read_bytes() == original
    endpoint = url + "/api/do/studio"
    assert post(endpoint, {"verb": "approve", "id": "wrong"})[0] == 400
    assert post(endpoint, {"verb": "approve", "id": draft["id"]}, token=None)[0] == 403
    undo = call(url, "approve", id=draft["id"])["undo"]
    assert b"Publish" in page.read_bytes()
    assert call(url, "inspect")["undo"] == undo
    assert post(endpoint, {"verb": "approve", "id": draft["id"]})[0] == 400
    call(url, "undo", id=undo["id"])
    assert page.read_bytes() == original and not call(url, "inspect")["undo"]


def test_stale_draft_and_undo_cannot_clobber_later_edits(served):
    url, project = served
    page = site(project)
    original = page.read_bytes()
    draft = call(url, "draft", **request(url))
    page.write_text("Saved elsewhere")
    endpoint = url + "/api/do/studio"
    assert post(endpoint, {"verb": "approve", "id": draft["id"]})[0] == 400
    assert page.read_text() == "Saved elsewhere"
    call(url, "discard", id=draft["id"])
    page.write_bytes(original)
    draft = call(url, "draft", **request(url))
    undo = call(url, "approve", id=draft["id"])["undo"]
    page.write_text("New changes")
    assert post(endpoint, {"verb": "undo", "id": undo["id"]})[0] == 400
    assert page.read_text() == "New changes"


def test_failed_project_gate_cannot_be_approved(served):
    url, project = served
    page = site(project)
    (project.cfg.primary / "FAIL").touch()
    draft = call(url, "draft", **request(url))
    assert not draft["passed"]
    assert post(url + "/api/do/studio", {"verb": "approve", "id": draft["id"]})[0] == 400
    assert "Publish" not in page.read_text()


def test_invalid_edit_targets_declined(served):
    url, project = served
    page = site(project)
    valid = request(url)
    for update in [
        dict(source="coder-1"),
        dict(url="http://other"),
        dict(revision=999),
        dict(engine="shell"),
        dict(selection={"path": "/../secret", "tag": "button"}),
        dict(request=""),
        dict(request="Delete everything"),
    ]:
        result = post(url + "/api/do/studio", {"verb": "draft", **valid, **update})
        assert result[0] == 400, result
    assert b">Save<" in page.read_bytes()


def test_claude_edits_are_bound_to_offered_files_and_unique_matches(served, monkeypatch):
    from forge import studio

    url, project = served
    page = site(project)
    valid = request(url, engine="claude", request="Give the save button a better label")
    answer = dict(file="../README.md", old="Save", new="Save report")
    monkeypatch.setattr(studio, "propose", lambda *args: answer)
    assert post(url + "/api/do/studio", {"verb": "draft", **valid})[0] == 400
    answer["file"] = "site/index.html"
    answer["old"] = ">"
    assert post(url + "/api/do/studio", {"verb": "draft", **valid})[0] == 400
    answer.update(old="Save")
    draft = call(url, "draft", **valid)
    assert b"Save report" in asset(draft)[2] and "Save report" not in page.read_text()


def test_vite_build_lifecycle_and_source_edits(served):
    url, project = served
    home = project.cfg.primary
    modules = os.environ.get("TEST_VITE_MODULES")
    if not modules:
        pytest.skip("provide a local Vite node_modules tree")
    (home / "node_modules").symlink_to(Path(modules), target_is_directory=True)
    (home / "package.json").write_text('{"scripts":{"dev":"vite"}}')
    page = home / "index.html"
    page.write_text('<button id="save">Save</button>')
    assert call(url, "inspect")["vite"]
    assert not status(url)["url"]
    call(url, "start")
    assert call(url, "inspect")["running"]

    def wait_for(expected):
        for _ in range(90):
            info = status(url)
            if info["url"] and expected in asset(info)[2]:
                return
            time.sleep(0.1)
        pytest.fail(str(call(url, "inspect")))

    wait_for(b">Save<")
    page.write_text('<button id="save">Save</button><p>Changed</p>')
    wait_for(b"Changed")
    draft = call(url, "draft", **request(url))
    assert draft["file"] == "index.html" and b"Publish" in asset(draft)[2]
    call(url, "approve", id=draft["id"])
    wait_for(b"Publish")
    call(url, "stop")
    assert not call(url, "inspect")["running"] and not status(url)["url"]


def test_select_compare_refine_approve_and_undo_in_chrome(served):
    browser()
    from playwright.sync_api import expect, sync_playwright

    url, project = served
    html = site(project)
    original = html.read_bytes()
    with sync_playwright() as pw:
        binary = shutil.which("google-chrome") or shutil.which("chromium")
        engine = pw.chromium.launch(
            channel=None if binary else "chrome", executable_path=binary, chromium_sandbox=True
        )
        page = engine.new_page(viewport={"width": 1400, "height": 900})
        page.set_default_timeout(4000)
        page.goto(url)

        def click(name):
            page.get_by_role("button", name=name, exact=True).click()

        click("Preview")
        frame = page.frame_locator("#siteframe")
        frame.locator("#save").wait_for()
        click("Select element")
        frame.locator("#save").focus()
        page.keyboard.press("Enter")
        expect(page.locator("#selected")).to_contain_text("Save")
        page.get_by_label("Edit request").fill("Change text to Publish")
        click("Preview edit")
        expect(page.frame_locator("#draftframe").locator("#save")).to_have_text("Publish")
        assert html.read_bytes() == original
        click("Before")
        assert page.locator("#draftframe").is_hidden()
        click("After")
        click("Split")
        assert page.get_by_role("slider", name="Comparison split").is_visible()
        page.get_by_label("Edit request").fill("Make it larger and blue")
        click("Preview edit")
        expect(page.frame_locator("#draftframe").locator("#save")).to_have_text("Publish")
        expect(page.locator("#editdiff")).to_contain_text("font-size")
        click("Approve")
        expect(frame.locator("#save")).to_have_text("Publish")
        assert "font-size" in html.read_text()
        click("Undo edit")
        expect(frame.locator("#save")).to_have_text("Save")
        assert html.read_bytes() == original
        page.set_viewport_size({"width": 360, "height": 780})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        engine.close()


def test_unfinished_draft_can_be_recovered_on_reopening_preview(served):
    url, project = served
    site(project)
    draft = call(url, "draft", **request(url))
    state = call(url, "inspect")
    assert state["pending"]["id"] == draft["id"]
    assert state["pending"]["selection"]["selector"] == "#save"
    assert asset(state["pending"])[0] == 200
    call(url, "discard", id=draft["id"])
    assert not call(url, "inspect")["pending"]
    assert asset(draft)[0] == 404


def test_change_to_other_gate_inputs_blocks_approval(served):
    url, project = served
    page = site(project)
    draft = call(url, "draft", **request(url))
    (project.cfg.primary / "FAIL").touch()
    assert post(url + "/api/do/studio", {"verb": "approve", "id": draft["id"]})[0] == 400
    assert ">Save<" in page.read_text()


def test_nested_or_renamed_button_keeps_its_target(served):
    url, project = served
    page = site(project)
    page.write_text('<div id="app"><button>Save</button></div>')
    target = dict(tag="button", text="Save", selector="#app > button:nth-child(1)", path="/")
    options = request(url, selection=target)
    draft = call(url, "draft", **options)
    for text in ["Make it larger", "Make it blue"]:
        draft = call(url, "draft", id=draft["id"], **(options | {"request": text}))
    assert b">Publish<" in asset(draft)[2]
    assert b"font-size" in asset(draft)[2] and b"background-color" in asset(draft)[2]


def test_matching_nested_text_never_changes_the_wrong_sibling(served):
    url, project = served
    page = site(project)
    page.write_text("<button>Save</button><button><span>Save</span></button>")
    target = dict(tag="button", text="Save", selector="body > button:nth-child(2)", path="/")
    response = post(url + "/api/do/studio", {"verb": "draft", **request(url, selection=target)})
    assert response[0] == 400


def test_vite_output_is_not_an_editable_source(served):
    url, project = served
    root = project.cfg.primary
    site(project)
    (root / "index.html").write_text("<div></div>")
    vite = root / "node_modules/vite/bin/vite.js"
    vite.parent.mkdir(parents=True)
    vite.touch()
    (root / "site").rename(root / "dist")
    code, response = post(url + "/api/do/studio", {"verb": "draft", **request(url)})
    assert code == 400 and "Vite" in response["message"]


def test_failed_save_preserves_previous_undo(served, monkeypatch):
    from forge import studio

    url, project = served
    site(project)
    first = call(url, "draft", **request(url))
    undo = call(url, "approve", id=first["id"])["undo"]
    draft = call(url, "draft", **request(url, request="Make it blue"))

    def fail(*args):
        raise OSError("Disk full")

    monkeypatch.setattr(studio, "publish", fail)
    assert post(url + "/api/do/studio", {"verb": "approve", "id": draft["id"]})[0] == 400
    assert call(url, "inspect")["undo"] == undo


def test_pending_review_survives_preview_idle_timeout(served, monkeypatch):
    from forge import preview

    url, project = served
    site(project)
    draft = call(url, "draft", **request(url))

    class Later:
        now = time.monotonic() + 120

        def monotonic(self):
            return self.now

    monkeypatch.setattr(preview, "time", Later())
    status(url)
    pending = call(url, "inspect")["pending"]
    assert asset(pending)[0] == 200
    assert call(url, "approve", id=draft["id"])["undo"]


def test_draft_dependency_caches_are_separate(project, tmp_path):
    from forge.studio import copy_project

    modules = project.cfg.primary / "node_modules"
    modules.mkdir()
    copy_project(project.cfg.primary, tmp_path / "draft")
    (tmp_path / "draft/node_modules/cache").write_text("changed")
    assert not (modules / "cache").exists()


def test_managed_server_resumes_when_preview_reopens(served, monkeypatch):
    from forge import webdev

    url, project = served
    modules = os.environ.get("TEST_VITE_MODULES")
    if not modules:
        pytest.skip("provide a local Vite node_modules tree")
    home = project.cfg.primary
    (home / "node_modules").symlink_to(Path(modules), target_is_directory=True)
    (home / "index.html").write_text("<p>Test</p>")
    monkeypatch.setattr(webdev, "IDLE", 0.2)
    call(url, "start")
    time.sleep(1.6)
    monkeypatch.setattr(webdev, "IDLE", 90)
    status(url)
    assert call(url, "inspect")["running"]
    call(url, "stop")
    status(url)
    assert not call(url, "inspect")["running"]


def test_tool_free_claude_component_proposal_in_vite(served, tmp_path, monkeypatch):
    """A stand-in CLI exercises the real launch, parser, Vite and project gate."""
    url, project = served
    modules = os.environ.get("TEST_VITE_MODULES")
    if not modules:
        pytest.skip("provide a local Vite node_modules tree")
    home = project.cfg.primary
    (home / "node_modules").symlink_to(Path(modules), target_is_directory=True)
    (home / "package.json").write_text('{"type":"module"}')
    (home / "vite.config.mjs").write_text("export default { build: { sourcemap: false } }")
    (home / "index.html").write_text(
        '<main></main><script type="module" src="/src/app.js"></script>'
    )
    (home / "src").mkdir()
    app = home / "src/app.js"
    app.write_text("""document.querySelector('main').innerHTML='<button id="save">Save</button>'""")
    fake = tmp_path / "claude"
    fake.write_text("""#!/usr/bin/env python3
import json,sys
args=sys.argv
assert args[args.index('--tools')+1] == ''
assert '--strict-mcp-config' in args
assert 'src/app.js' in args[args.index('-p')+1]
print(json.dumps(dict(type='result',is_error=False,structured_output=dict(
    file='src/app.js',old='>Save<',new='>Confirm save<'))))
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    call(url, "start")
    for _ in range(70):
        if status(url)["url"]:
            break
        time.sleep(0.1)
    draft = call(url, "draft", **request(url, engine="claude", request="Make the label explicit"))
    assert draft["passed"] and draft["file"] == "src/app.js"
    assert "Confirm save" not in app.read_text()
    call(url, "approve", id=draft["id"])
    assert "Confirm save" in app.read_text()


def test_pending_subpage_comparison_reopens_on_the_same_page(served):
    browser()
    from playwright.sync_api import expect, sync_playwright

    url, project = served
    html = site(project)
    (html.parent / "about.html").write_text(html.read_text())
    html.write_text('<a href="/about.html">About</a>')
    with sync_playwright() as pw:
        binary = shutil.which("google-chrome") or shutil.which("chromium")
        engine = pw.chromium.launch(
            channel=None if binary else "chrome", executable_path=binary, chromium_sandbox=True
        )
        page = engine.new_page()
        page.set_default_timeout(4500)
        page.goto(url)

        def click(name):
            page.get_by_role("button", name=name, exact=True).click()

        click("Preview")
        frame = page.frame_locator("#siteframe")
        frame.locator("a").focus()
        page.keyboard.press("Enter")
        frame.locator("button").wait_for()
        click("Select element")
        frame.locator("button").focus()
        page.keyboard.press("Enter")
        page.get_by_label("Edit request").fill("Change text to Publish")
        click("Preview edit")
        expect(page.frame_locator("#draftframe").locator("button")).to_have_text("Publish")
        page.reload()
        click("Preview")
        click("Before")
        expect(frame.locator("button")).to_have_text("Save", timeout=2500)
        engine.close()


@pytest.mark.parametrize(
    "other",
    ["<button>Save<span hidden> draft</span></button>", '<button aria-label="Save"></button>'],
)
def test_hidden_content_cannot_redirect_local_edits_to_a_sibling(served, other):
    url, project = served
    page = site(project)
    page.write_text("<button>Save</button>" + other)
    target = dict(tag="button", text="Save", selector="body > button:nth-child(2)", path="/")
    opts = request(url, selection=target, request="Make it blue")
    code, _ = post(url + "/api/do/studio", {"verb": "draft", **opts})
    assert code == 400


@pytest.mark.parametrize("sibling", ["Save", "Cancel"])
def test_split_keeps_the_selected_element_in_view(served, sibling):
    browser()
    from playwright.sync_api import expect, sync_playwright

    url, project = served
    html = site(project)
    html.write_text(
        f'<div style="height:2000px"></div><button>{sibling}</button>'
        '<button>Save</button><div style="height:1600px"></div>'
    )
    with sync_playwright() as pw:
        binary = shutil.which("google-chrome") or shutil.which("chromium")
        engine = pw.chromium.launch(
            channel=None if binary else "chrome", executable_path=binary, chromium_sandbox=True
        )
        page = engine.new_page()
        page.set_default_timeout(4500)
        page.goto(url)

        def click(name):
            page.get_by_role("button", name=name, exact=True).click()

        click("Preview")
        frame = page.frame_locator("#siteframe")
        selected = frame.locator("button").nth(1)
        selected.evaluate("el=>window.scrollTo(0,1700)")
        click("Select element")
        selected.focus()
        page.keyboard.press("Enter")
        page.get_by_label("Edit request").fill("Change text to Publish")
        click("Preview edit")
        after = page.frame_locator("#draftframe")
        expect(after.locator("button").nth(1)).to_have_text("Publish", timeout=3500)
        expect(after.locator("button").first).to_have_text(sibling)
        click("Split")
        page.wait_for_function("document.querySelector('#draftframe').style.clipPath !== ''")
        assert after.locator("button").last.evaluate("el=>window.scrollY") == 1700
        assert selected.evaluate("el=>window.scrollY") == 1700
        engine.close()
