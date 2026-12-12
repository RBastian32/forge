"""User journeys in a disposable Chrome session. No projects or messages are sent."""

import shutil

import pytest
from test_visual import browser

from forge import ui


@pytest.fixture
def workspace(project):
    browser()
    from playwright.sync_api import sync_playwright

    data = dict(ui.snapshot(project), app={"projects": []})
    sent = []
    errors = []

    def serve(route):
        request = route.request
        if request.method == "POST":
            sent.append((request.url.split("/")[-1], request.post_data_json))
            route.fulfill(status=400, json={"message": "Try again"})
        elif "/api/snapshot" in request.url:
            route.fulfill(json=data)
        elif "/api/" in request.url:
            route.fulfill(json={"checks": []})
        else:
            route.fulfill(body=ui.page(), content_type="text/html")

    with sync_playwright() as pw:
        binary = shutil.which("google-chrome") or shutil.which("chromium")
        engine = pw.chromium.launch(
            channel=None if binary else "chrome", executable_path=binary, chromium_sandbox=True
        )
        page = engine.new_page(viewport={"width": 1366, "height": 768})
        page.set_default_timeout(2200)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", serve)
        yield page, data, sent
        engine.close()
        assert not errors


def test_first_project_is_a_page_and_preserves_fields_on_refresh_and_failure(workspace):
    page, data, sent = workspace
    data["empty"] = True
    page.goto("https://preview.invalid/")
    page.get_by_role("heading", name="Create your first project").wait_for()
    assert page.locator("#drawer").is_hidden()
    page.get_by_label("Project name").fill("Garden log")
    folder = page.get_by_label("Project folder")
    assert folder.input_value() == "~/projects/garden-log"
    folder.fill("~/my-garden")
    page.get_by_label("Project name").fill("Garden")
    page.get_by_role("radio", name="Local only", exact=False).check()
    page.evaluate("refresh()")
    page.set_viewport_size({"width": 360, "height": 780})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="Create project").click()
    page.get_by_text("Try again").wait_for()
    assert folder.input_value() == "~/my-garden"
    assert sent == [
        ("new-project", dict(project="", name="Garden", folder="~/my-garden", github="off"))
    ]


def test_overview_focus_board_and_team_keep_drafts(workspace):
    page, data, sent = workspace
    data["inbox"] = [
        dict(kind="parked", bead=f"a-{i}", title=f"Work {i}", question=f"Question {i}")
        for i in range(3)
    ]
    data["usage"] = [dict(provider="codex", weekly=45)]
    page.goto("https://preview.invalid/")
    page.get_by_text("Question 0").wait_for()
    assert page.get_by_text("Question 1").is_hidden()
    assert page.locator("#fuel").is_hidden()
    page.get_by_role("button", name="Usage").click()
    assert "55%" in page.locator("#fuel").inner_text()
    page.keyboard.press("Escape")
    page.get_by_role("button", name="View all 3").click()
    assert page.get_by_text("Question 1").is_visible()
    page.locator("#asks textarea").nth(1).fill("Draft answer")
    page.locator("#say").fill("An idea")
    for name, region in [("Tasks", "#board"), ("Team", "#working"), ("Overview", "#needs")]:
        page.get_by_role("button", name=name, exact=True).click()
        page.evaluate("refresh()")
        assert page.locator(region).is_visible()
        assert page.locator("#board").is_visible() == (name == "Tasks")
    assert page.locator("#asks textarea").nth(1).input_value() == "Draft answer"
    assert page.locator("#say").input_value() == "An idea"
    assert not sent


def test_mobile_planning_starter_is_an_editable_draft(workspace):
    page, data, sent = workspace
    data["project"] = "A project with a very long name " * 4
    page.set_viewport_size({"width": 360, "height": 780})
    page.goto("https://preview.invalid/")
    page.get_by_role("button", name="Plan", exact=True).click()
    page.get_by_role("button", name="Build a website").click()
    box = page.locator("#say")
    assert "website" in box.input_value()
    assert page.evaluate("document.activeElement.id") == "say"
    assert not sent
    box.fill("My own idea")
    page.get_by_role("button", name="Overview", exact=True).click()
    assert page.locator("#talk").is_hidden()
    page.get_by_role("button", name="Plan", exact=True).click()
    assert box.input_value() == "My own idea"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#send").click()
    page.get_by_text("Try again").wait_for()
    assert box.input_value() == "My own idea"
    assert sent == [("chat", dict(project="", text="My own idea"))]


def test_mobile_project_creation_opens_planning_in_the_created_project(workspace):
    page, data, sent = workspace
    data["empty"] = True
    page.set_viewport_size({"width": 375, "height": 812})

    def create(route):
        assert route.request.post_data_json["github"] == "off"
        data.update(empty=False, project="My garden", key="my-garden")
        route.fulfill(json={"data": {"key": "my-garden"}})

    page.route("**/api/do/new-project", create)
    page.goto("https://preview.invalid/")
    page.get_by_label("Project name").fill("My garden")
    page.get_by_role("radio", name="Local only", exact=False).check()
    page.get_by_role("button", name="Create project").click()
    page.get_by_text("My garden", exact=True).wait_for()
    assert "?p=my-garden" in page.url
    page.get_by_role("button", name="Create an app").wait_for()
    page.locator("#say").fill("Garden planner")
    page.locator("#send").click()
    page.get_by_text("Try again").wait_for()
    assert sent == [("chat", dict(project="my-garden", text="Garden planner"))]


def test_blank_project_has_a_clear_first_action(workspace):
    page, data, sent = workspace
    page.goto("https://preview.invalid/")
    page.get_by_role("button", name="Start planning").click()
    assert page.evaluate("document.activeElement.id") == "say"
    assert not sent
    data["inbox"] = [dict(kind="parked", bead="a", title="Task", question="Ready?")]
    page.evaluate("refresh()")
    assert page.get_by_role("button", name="Start planning").is_hidden()
    assert page.get_by_text("Ready?").is_visible()


def test_phone_retains_the_project_repository_link(workspace):
    page, data, _ = workspace
    data["repo"] = "https://github.com/example/garden"
    page.set_viewport_size({"width": 360, "height": 780})
    page.goto("https://preview.invalid/")
    page.locator("#project").wait_for()
    link = page.get_by_role("link", name="Repository", exact=False)
    assert link.is_visible()
    assert link.get_attribute("href") == data["repo"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_short_desktop_can_reach_chat_controls(workspace):
    page, _, _ = workspace
    page.set_viewport_size({"width": 1024, "height": 360})
    page.goto("https://preview.invalid/")
    page.locator("#send").wait_for()
    assert page.evaluate("""() => {
        const chat = document.querySelector(".chat").getBoundingClientRect();
        return ["say", "send"].every(id => {
            const box = document.getElementById(id).getBoundingClientRect();
            return box.bottom <= chat.bottom && box.top >= chat.top;
        });
    }""")


def test_starters_can_be_swapped_until_the_user_edits(workspace):
    page, _, sent = workspace
    page.goto("https://preview.invalid/")
    website = page.get_by_role("button", name="Build a website")
    website.click()
    page.get_by_role("button", name="Create an app").click()
    box = page.locator("#say")
    assert "app" in box.input_value()
    box.fill("I wrote this")
    website.click()
    assert box.input_value() == "I wrote this"
    assert not sent


def test_starting_a_new_chat_does_not_erase_history_without_confirmation(workspace):
    page, data, sent = workspace
    data["chat"]["messages"] = [dict(who="you", text="Keep this conversation")]
    page.goto("https://preview.invalid/")
    page.get_by_role("button", name="New chat").click()
    page.get_by_role("button", name="Cancel").click()
    assert not sent
    page.get_by_role("button", name="New chat").click()
    page.get_by_role("button", name="Clear chat").click()
    page.get_by_text("Try again").wait_for()
    assert sent == [("chat-clear", dict(project=""))]


def test_project_switcher_is_readable_with_repository_and_setup_warning(workspace):
    page, data, _ = workspace
    data["project"] = "Garden log"
    data["repo"] = "https://github.com/example/garden"
    data["app"]["setup"] = {"failed": 1}
    page.set_viewport_size({"width": 320, "height": 640})
    page.goto("https://preview.invalid/")
    page.locator("#setupbtn .flag").wait_for()
    assert page.locator("#project").bounding_box()["width"] >= 60
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#switch summary").click()
    assert page.get_by_role("button", name="New project", exact=False).is_visible()
