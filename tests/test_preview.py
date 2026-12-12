"""Exercise preview through the real loopback app with a disposable web project."""

import http.client
import shutil
import threading
from urllib.parse import urlsplit

import pytest
from test_ui import post
from test_ui import served as served  # noqa: F401
from test_visual import browser

from forge import ui


def build(folder, name="Garden"):
    root = folder / "dist"
    root.mkdir(parents=True)
    (root / "index.html").write_text(
        f"<!doctype html><title>{name}</title><h1>{name}</h1><button>Water</button>"
        '<script type="module" src="/app.js"></script>'
    )
    (root / "app.js").write_text(
        'document.querySelector("button").onclick=()=>document.querySelector("h1")'
        '.textContent="Watered";'
    )
    return root


def status(url, source="main"):
    code, result = post(url + "/api/do/preview", {"source": source})
    assert code == 200, result
    return result["data"]


def asset(info, path="/", host=None):
    target = urlsplit(info["url"])
    client = http.client.HTTPConnection("127.0.0.1", target.port, timeout=3)
    try:
        client.request("GET", path, headers={"Host": host or target.netloc})
        res = client.getresponse()
        return res.status, res.headers, res.read()
    finally:
        client.close()


def test_preview_requires_token_and_rejects_unknown_sources(served):
    url, project = served
    build(project.cfg.primary)
    endpoint = url + "/api/do/preview"
    assert post(endpoint, {}, token=None)[0] == 403
    assert post(endpoint, {"project": "missing"})[0] == 400
    assert post(endpoint, {"source": "../other"})[0] == 400
    assert post(endpoint, {"source": "coder-99"})[0] == 400
    assert post(endpoint, {"source": None})[0] == 400


def test_preview_detects_build_changes_and_separates_worker_copies(served):
    url, project = served
    home = project.cfg.primary
    (home / "index.html").write_text("Never serve the repository root")
    assert not status(url)["url"]
    root = build(home)
    info = status(url)
    assert info["root"] == "dist"
    assert urlsplit(info["url"]).port != urlsplit(url).port
    assert status(url) == info
    code, headers, body = asset(info)
    assert code == 200 and b"Garden" in body
    assert "sandbox allow-scripts" in headers["Content-Security-Policy"]
    assert "no-store" in headers["Cache-Control"]
    assert asset(info, "/app.js?v=1")[0] == 200
    assert status(url)["revision"] == info["revision"]
    (root / "app.js").write_text("document.title='Watered'")
    assert status(url)["revision"] != info["revision"]
    build(project.cfg.coder_worktrees()[0], "Worker")
    other = status(url, "coder-1")
    assert other["url"] != info["url"]
    assert b"Worker" in asset(other)[2]
    assert b"Garden" in asset(info)[2]
    (root / "index.html").unlink()
    assert not status(url)["url"]
    assert asset(info)[0] == 404


def test_preview_only_reads_public_assets_inside_the_build(served):
    url, project = served
    home = project.cfg.primary
    root = build(home)
    (home / "secret.json").write_text("private")
    (root / "link.json").symlink_to(home / "secret.json")
    (root / "private").symlink_to(home, target_is_directory=True)
    (root / ".env.js").write_text("private")
    (root / "config.toml").write_text("private")
    (root / "hard.json").hardlink_to(home / "secret.json")
    sub = root / "about"
    sub.mkdir()
    (sub / "index.html").write_text("About")
    info = status(url)
    assert asset(info, "/about/")[2] == b"About"
    assert asset(info, host="example.com")[0] == 404
    for name in (
        "link.json",
        "private/secret.json",
        "hard.json",
        ".env.js",
        "config.toml",
        "%2e%2e/secret.json",
        "api/snapshot",
        "%00.js",
        "about/../app.js",
    ):
        assert asset(info, "/" + name)[0] == 404, name
    root.rename(home / "saved")
    root.symlink_to(home / "saved", target_is_directory=True)
    assert asset(info)[0] == 404
    assert not status(url)["url"]


def test_preview_service_stops_with_the_app(project):
    build(project.cfg.primary)
    server = ui.make_server(project, token="tok")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        info = status(f"http://127.0.0.1:{server.server_port}")
        assert asset(info)[0] == 200
    finally:
        server.shutdown()
        server.server_close()
    with pytest.raises(OSError):
        asset(info)


def test_live_preview_in_chrome(served):
    browser()
    from playwright.sync_api import expect, sync_playwright

    url, project = served
    errors = []
    with sync_playwright() as pw:
        binary = shutil.which("google-chrome") or shutil.which("chromium")
        engine = pw.chromium.launch(
            channel=None if binary else "chrome", executable_path=binary, chromium_sandbox=True
        )
        page = engine.new_page(viewport={"width": 1380, "height": 860})
        page.set_default_timeout(4000)
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(url)
        page.locator("#say").fill("Keep my draft")
        page.get_by_role("button", name="Preview", exact=True).click()
        page.get_by_text("Waiting for a web build").wait_for()
        root = build(project.cfg.primary)
        frame = page.frame_locator("#siteframe")
        heading = frame.locator("h1")
        expect(heading).to_have_text("Garden", timeout=8000)
        assert page.locator("#siteframe").get_attribute("sandbox") == "allow-scripts"
        assert heading.evaluate("el => window.origin") == "null"
        # Locator.click adds the frame offset but misses the CSS scale. Click the
        # displayed coordinates, exercising actual pointer hit testing in Chrome.
        area = page.locator("#siteframe").bounding_box()
        button = frame.get_by_text("Water", exact=True).evaluate("el => el.getBoundingClientRect()")
        scale = area["width"] / 1440
        page.mouse.click(
            area["x"] + (button["x"] + button["width"] / 2) * scale,
            area["y"] + (button["y"] + button["height"] / 2) * scale,
        )
        expect(heading).to_have_text("Watered")
        for device, width in [("Mobile", 390), ("Tablet", 768), ("Desktop", 1440)]:
            page.get_by_role("button", name=device, exact=True).click()
            assert heading.evaluate("el => innerWidth") == width
        expect(heading).to_have_text("Watered")
        page.get_by_role("button", name="Reload preview").click()
        expect(heading).to_have_text("Garden")
        (root / "app.js").write_text('document.querySelector("h1").textContent="Rebuilt"')
        expect(heading).to_have_text("Rebuilt", timeout=8000)
        build(project.cfg.coder_worktrees()[0], "Work in progress")
        page.get_by_label("Preview source").select_option("coder-1")
        expect(heading).to_have_text("Work in progress")
        page.get_by_role("button", name="Expand preview").click()
        assert page.locator("#siteframe").bounding_box()["width"] > 950
        page.keyboard.press("Escape")
        assert page.locator("#say").is_visible()
        page.set_viewport_size({"width": 360, "height": 780})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("button", name="Overview", exact=True).click()
        assert not page.locator("#siteframe").get_attribute("src")
        page.get_by_role("button", name="Plan", exact=True).click()
        assert page.locator("#say").input_value() == "Keep my draft"
        assert not errors
        engine.close()


def test_preview_declares_utf8_for_pages_without_metadata(served):
    url, project = served
    build(project.cfg.primary, "Café ☀️ — Hi")
    code, headers, body = asset(status(url))
    assert code == 200
    assert headers.get_content_charset() == "utf-8"
    assert "Café ☀️ — Hi" in body.decode(headers.get_content_charset())


@pytest.mark.parametrize("missing", [False, True])
def test_escape_after_interacting_inside_expanded_site(served, missing):
    browser()
    from playwright.sync_api import expect, sync_playwright

    url, project = served
    root = build(project.cfg.primary)
    if missing:
        (root / "index.html").write_text('<a href="/lost.html">Missing page</a>')
    with sync_playwright() as pw:
        binary = shutil.which("google-chrome") or shutil.which("chromium")
        engine = pw.chromium.launch(
            channel=None if binary else "chrome", executable_path=binary, chromium_sandbox=True
        )
        page = engine.new_page()
        page.goto(url)
        page.get_by_role("button", name="Preview", exact=True).click()
        frame = page.frame_locator("#siteframe")
        button = frame.locator("a" if missing else "button")
        button.wait_for(timeout=5000)
        page.get_by_role("button", name="Expand preview").click()
        button.focus()
        page.keyboard.press("Enter")
        if missing:
            expect(frame.locator("h1")).to_be_visible()
            assert page.frames[-1].url.endswith("/lost.html")
        assert page.evaluate("document.activeElement.id") == "siteframe"
        page.keyboard.press("Escape")
        expect(page.get_by_role("button", name="Expand preview")).to_be_visible(timeout=1500)
        engine.close()
