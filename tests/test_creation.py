import json
import os

import pytest
from setup_fakes import install
from test_app import post
from test_app import served as served
from test_visual import browser
from test_workspace import workspace as workspace

from forge import config, ui

from conftest import git


def create(home, kind="website", **kw):
    return ui.new_project(
        dict(
            name="Garden log",
            folder=str(home),
            template=kind,
            idea="Grow basil",
            github="off",
            **kw,
        )
    )


def test_site_created_from_idea(tmp_path, fake_bin):
    install(fake_bin)
    home = tmp_path / "garden"
    made = create(home)
    assert made.ok, made.message
    assert (home / "site/index.html").exists()
    assert "Grow basil" in (home / "docs/brief.md").read_text()
    assert "unittest" in config.load(home / "forge.toml").project.gate
    assert git(home, "show", "HEAD:site/index.html")
    assert not git(home, "remote")
    assert made.data["preview"] and made.data["gate"]["passed"]


def test_never_scaffold_over_existing_repo_or_outside_template(repo, fake_bin):
    install(fake_bin)
    assert not create(repo).ok
    assert not create(repo.parent / "bad", "../../evil").ok
    assert not (repo.parent / "bad").exists()
    assert not (repo / "site").exists()
    assert create(repo, "existing").ok


@pytest.mark.parametrize("kind", ["react", "dashboard", "fullstack", "mobile"])
def test_starters_have_quality_checks_and_preview(tmp_path, kind):
    from forge import starters

    starters.write(tmp_path, kind, "Plants", "Plan")
    pkg = json.loads((tmp_path / "package.json").read_text())
    assert "vitest" in pkg["scripts"]["test"]
    assert "vite build" in pkg["scripts"]["build"]
    assert (tmp_path / "src/main.tsx").exists()
    if kind == "dashboard":
        assert {"recharts", "tailwindcss"} <= pkg["dependencies"].keys()
    if kind == "fullstack":
        assert "sqlite3" in (tmp_path / "api.py").read_text()
    if kind == "mobile":
        assert (tmp_path / "public/app.webmanifest").exists()


@pytest.mark.skipif(not os.getenv("TEST_STARTERS"), reason="needs npm registry")
@pytest.mark.parametrize("kind", ["react", "dashboard", "fullstack", "mobile"])
def test_real_npm_start(tmp_path, fake_bin, kind):
    install(fake_bin)
    (fake_bin / "uv").unlink()
    home = tmp_path / "demo"
    made = create(home, kind)
    assert made.ok, made.message
    assert made.data["gate"]["passed"], made.data["gate"]
    assert (home / "dist/index.html").exists()
    assert "npm ci" in config.load(home / "forge.toml").project.setup
    assert not git(home, "status", "--porcelain")


def desk(url, verb, **kw):
    return post(url + "/api/do/workbench", dict(verb=verb, **kw))


def test_versions_guard_dirty_files_and_restore_without_rewriting_history(served):
    url, p = served
    root = p.cfg.primary
    old = git(root, "rev-parse", "HEAD")
    (root / "README.md").write_text("new")
    (root / ".env").write_text("local")
    code, reply = desk(url, "save", head=old)
    assert code == 200, reply
    assert ".env" not in git(root, "ls-files")
    new = git(root, "rev-parse", "HEAD")
    assert old != new
    assert desk(url, "restore", head=new, version=old)[0] == 400
    (root / ".env").unlink()
    assert desk(url, "restore", head=old, version=old)[0] == 400
    assert desk(url, "restore", head=new, version=old)[0] == 200
    assert git(root, "rev-parse", "HEAD^") == new
    assert (root / "README.md").read_text() == "# demo\n"
    assert desk(url, "inspect", project="missing")[0] == 400


def test_health_is_measured_and_stale_after_edit(served):
    browser()
    url, p = served
    root = p.cfg.primary
    (root / "site").mkdir()
    html = root / "site/index.html"
    html.write_text("<h1>Green</h1>")
    git(root, "add", "site")
    git(root, "commit", "-m", "website")
    code, reply = desk(url, "check")
    assert code == 200, reply
    report = reply["data"]["health"]
    assert report["passed"] and report["desktop"] and report["mobile"]
    assert desk(url, "image", version=git(root, "rev-parse", "HEAD"), size="mobile")[1]["data"][
        "png"
    ]
    html.write_text("<h1>Blue</h1>")
    assert not desk(url, "inspect")[1]["data"]["health"]
    assert desk(url, "image", version="../secret", size="mobile")[0] == 400


def test_release_requires_exact_reviewed_files_and_destination(served, monkeypatch):
    from forge import workbench

    url, p = served
    root = p.cfg.primary / "site"
    root.mkdir()
    (root / "index.html").write_text("one")
    (root / ".env").write_text("private")
    (root / "outside.js").symlink_to(p.cfg.primary / "README.md")
    sent = []

    def send(path, site, prod):
        sent.append((sorted(f.name for f in path.iterdir()), site, prod))
        return "https://trial.netlify.app"

    monkeypatch.setattr(workbench, "netlify", send)
    opts = dict(site="garden", prod=False)
    token = desk(url, "manifest", **opts)[1]["data"]["digest"]
    assert desk(url, "deploy", digest=token, site="garden", prod=True)[0] == 400
    (root / "index.html").write_text("two")
    assert desk(url, "deploy", digest=token, **opts)[0] == 400
    assert not sent
    token = desk(url, "manifest", **opts)[1]["data"]["digest"]
    assert desk(url, "deploy", digest=token, **opts)[0] == 200
    assert sent == [(["index.html"], "garden", False)]


def test_idea_flow_defaults_to_local_and_preserves_draft(workspace):
    page, data, sent = workspace
    data["empty"] = True
    page.goto("https://preview.invalid/")
    page.get_by_label("Project idea").fill("Build a spending dashboard")
    assert page.get_by_label("Project name").input_value()
    assert page.locator("#template").input_value() == "dashboard"
    page.get_by_role("button", name="Review plan").click()
    page.get_by_label("First version").fill("Weekly chart")
    page.get_by_role("button", name="Create project").click()
    page.get_by_text("Try again").wait_for()
    assert sent[0][1]["github"] == "off"
    assert "Weekly chart" in sent[0][1]["idea"]
    assert "spending dashboard" in sent[0][1]["idea"]
    page.set_viewport_size({"width": 360, "height": 780})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_gallery_and_workbench(workspace):
    page, data, _ = workspace
    data["app"]["projects"] = [dict(name="Example", key="example", running=False)]
    page.goto("https://preview.invalid/")
    page.get_by_role("button", name="Projects", exact=True).click()
    page.get_by_role("link", name="Example", exact=False).wait_for()
    page.get_by_role("button", name="Back to workspace").click()
    page.get_by_role("button", name="History", exact=True).click()
    page.get_by_text("Try again").wait_for()


def test_duplicate_with_fresh_state_and_read_only_code(served, tmp_path, fake_bin):
    install(fake_bin)
    url, p = served
    home = p.cfg.primary
    (home / "site").mkdir()
    (home / "site/index.html").write_text("tracked")
    git(home, "add", "site")
    git(home, "commit", "-m", "site")
    (home / "site/index.html").write_text("unsaved")
    assert desk(url, "file", file="site/index.html")[1]["data"]["text"] == "unsaved"
    assert desk(url, "file", file="../secret")[0] == 400
    other = tmp_path / "second"
    code, reply = desk(
        url, "duplicate", folder=str(other), name="Second", head=git(home, "rev-parse", "HEAD")
    )
    assert code == 200, reply
    assert (other / "site/index.html").read_text() == "tracked"
    assert not git(other, "remote")
    assert config.load(other / "forge.toml").project.name == "second"


def test_python_and_existing_detection(tmp_path, fake_bin):
    install(fake_bin)
    new = tmp_path / "python"
    assert create(new, "python").ok
    assert (new / "main.py").is_file()
    assert "pytest" in config.load(new / "forge.toml").project.gate
    existing = tmp_path / "old"
    existing.mkdir()
    git(existing, "init", "-b", "main")
    (existing / "site").mkdir()
    (existing / "site/index.html").write_text("original")
    git(existing, "add", "site")
    git(existing, "commit", "-m", "first")
    assert create(existing, "existing").ok
    assert not (existing / "pyproject.toml").exists()
    assert (existing / "site/index.html").read_text() == "original"


def test_clean_site_reports_thumbnail_and_can_plan_from_the_workspace(served, fake_bin, tmp_path):
    browser()
    from playwright.sync_api import expect, sync_playwright

    install(fake_bin)
    url, p = served
    home = tmp_path / "plants"
    with sync_playwright() as driver:
        engine = driver.chromium.launch(channel="chrome", chromium_sandbox=True)
        page = engine.new_page(viewport={"width": 1300, "height": 820})
        page.set_default_timeout(10000)
        page.goto(url)
        page.get_by_role("button", name="Projects", exact=True).click()
        page.get_by_label("Project idea").fill("Build a plant website")
        page.get_by_label("Project folder").fill(str(home))
        page.get_by_role("button", name="Create project").click()
        page.wait_for_url("**#preview")
        page.frame_locator("#siteframe").locator("h1").wait_for()
        assert "plant website" in page.locator("#say").input_value()
        page.get_by_role("button", name="Health", exact=True).click()
        page.get_by_role("button", name="Run checks").click()
        page.get_by_role("button", name="See screenshots").wait_for(timeout=18000)
        page.get_by_role("button", name="Close", exact=True).click()
        page.get_by_role("button", name="Projects", exact=True).click()
        expect(page.locator("#recentprojects img")).to_have_count(1)
        engine.close()


def test_does_not_certify_changes_made_during_a_check(served, monkeypatch):
    from forge import gate

    url, p = served

    def writes(*args, **kwargs):
        (p.cfg.primary / "README.md").write_text("changed after tests finished")
        return gate.GateResult(True, 0, 0.1, "", "true")

    monkeypatch.setattr(gate, "run_gate", writes)
    assert desk(url, "check")[0] == 400
    assert not desk(url, "inspect")[1]["data"]["health"]


def test_blank_page_does_not_pass_layout_check(served):
    browser()
    url, p = served
    root = p.cfg.primary / "site"
    root.mkdir()
    (root / "index.html").write_text("<body></body>")
    report = desk(url, "check")[1]["data"]["health"]
    assert report["desktop"] is False and report["mobile"] is False


def test_pre_forge_restore_keeps_project(served):
    url, p = served
    home = p.cfg.primary
    git(home, "rm", "forge.toml")
    git(home, "commit", "-m", "without configuration")
    old = git(home, "rev-parse", "HEAD")
    git(home, "revert", "--no-edit", old)
    head = git(home, "rev-parse", "HEAD")
    assert desk(url, "restore", head=head, version=old)[0] == 400
    assert (home / "forge.toml").exists() and git(home, "rev-parse", "HEAD") == head


def test_existing_local_only_never_pushes_to_an_existing_origin(tmp_path, fake_bin):
    install(fake_bin)
    home = tmp_path / "old"
    home.mkdir()
    git(home, "init", "-b", "main")
    git(home, "remote", "add", "origin", str(tmp_path / "remote.git"))
    (home / "site").mkdir()
    (home / "site/index.html").write_text("project")
    git(home, "add", "site")
    git(home, "commit", "-m", "init")
    assert create(home, "existing").ok
    assert not config.load(home / "forge.toml").ship.push


def test_retry_after_missing_tool(tmp_path, monkeypatch, fake_bin):
    import shutil

    install(fake_bin)
    real = shutil.which
    home = tmp_path / "retry"
    with monkeypatch.context() as ctx:
        ctx.setattr(shutil, "which", lambda tool: None if tool == "bd" else real(tool))
        assert not create(home).ok
    assert not home.exists()
    assert create(home).ok


def test_two_captures_can_load_while_the_editor_is_busy(project):
    import threading

    server = ui.make_server(project, token="tok")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        key = git(project.cfg.primary, "rev-parse", "HEAD")
        folder = project.cfg.state_dir / "captures" / key
        folder.mkdir(parents=True)
        (folder / "mobile.png").write_bytes(b"png")
        with server.RequestHandlerClass.hub.editor(project).lock:
            code, _ = desk(
                f"http://127.0.0.1:{server.server_port}", "image", version=key, size="mobile"
            )
            assert code == 200
    finally:
        server.shutdown()
        server.server_close()


def test_project_name_drops_trailing_filler(workspace):
    page, data, _ = workspace
    data["empty"] = True
    page.goto("https://preview.invalid/")
    page.get_by_label("Project idea").fill("Build a spending dashboard for my household.")
    assert page.get_by_label("Project name").input_value() == "Spending Dashboard"


@pytest.mark.skipif(not os.getenv("TEST_STARTERS"), reason="needs npm registry")
def test_sqlite_counter_loads_existing_value(tmp_path):
    import subprocess

    from playwright.sync_api import expect, sync_playwright

    from forge import starters

    browser()
    starters.write(tmp_path, "fullstack", "Counter", "")
    subprocess.run(
        ["npm", "install", "--ignore-scripts", "--no-fund", "--no-audit"], cwd=tmp_path, check=True
    )
    subprocess.run(["npm", "run", "build"], cwd=tmp_path, check=True)

    def serve(route):
        path = route.request.url.split("8000/")[1]
        if path.startswith("api/count"):
            return route.fulfill(json=8)
        route.fulfill(path=tmp_path / "dist" / (path or "index.html"))

    with sync_playwright() as driver:
        engine = driver.chromium.launch(channel="chrome", chromium_sandbox=True)
        page = engine.new_page()
        page.route("**/*", serve)
        page.goto("http://127.0.0.1:8000/")
        expect(page.locator("[aria-live]")).to_contain_text("8", timeout=2000)
        engine.close()


def test_failed_build_never_relabels_stale_dist(served):
    browser()
    url, p = served
    home = p.cfg.primary
    (home / "dist").mkdir()
    (home / "dist/index.html").write_text("<h1>Old success</h1>")
    (home / "FAIL").touch()
    git(home, "add", "dist", "FAIL")
    git(home, "commit", "-m", "failed build")
    data = desk(url, "check")[1]["data"]
    assert not data["health"]["passed"]
    assert not data["pictures"] and not data["health"].get("desktop")


def test_save_leaves_hidden_project_state_out(served):
    url, p = served
    home = p.cfg.primary
    file = home / ".forge/precedents.md"
    file.parent.mkdir(exist_ok=True)
    file.write_text("original")
    git(home, "add", ".forge/precedents.md")
    git(home, "commit", "-m", "setup")
    (home / "README.md").write_text("visible")
    file.write_text("changed")
    before = desk(url, "inspect")[1]["data"]
    assert before["changed"] == ["README.md"]
    assert desk(url, "save", head=before["head"])[0] == 200
    assert git(home, "show", "HEAD:.forge/precedents.md") == "original"
    assert file.read_text() == "changed"


def test_static_site_has_standalone_proof_commands(fake_bin, tmp_path):
    from forge.gate import run_gate

    install(fake_bin)
    (fake_bin / "uv").write_text("#!/bin/sh\nexit 97\n")
    home = tmp_path / "sitecheck"
    assert create(home).ok
    cfg = config.load(home / "forge.toml")
    for command in [
        cfg.tests.command.format(files="tests/test_site.py"),
        cfg.review.repro_command.format(file="tests/test_site.py"),
    ]:
        assert run_gate(command, home).passed
    (home / "site/index.html").write_text("empty")
    assert not run_gate(command, home).passed


def test_unittest_errors_do_not_count_as_failing_assertions():
    from forge import gate

    def failing(line):
        return gate.test_failure(
            gate.GateResult(False, 1, 0.1, line, "python3 -m unittest test.py")
        )

    assert failing("FAILED (failures=1)")
    assert not failing("FAILED (errors=1)")
    assert not failing("FAILED (failures=1, errors=1)")


def test_save_stops_when_contents_change_since_review(served):
    url, p = served
    page = p.cfg.primary / "README.md"
    page.write_text("first")
    before = desk(url, "inspect")[1]["data"]
    page.write_text("second")
    assert desk(url, "save", head=before["head"], stamp=before.get("stamp"))[0] == 400
    assert git(p.cfg.primary, "rev-parse", "HEAD") == before["head"]


def test_health_distinguishes_recorded_review_and_gate_only_merges(served):
    from forge import findings

    url, p = served
    head = git(p.cfg.primary, "rev-parse", "HEAD")
    p.store.event("merge", bead="demo-1", sha=head)
    p.store.set_bead_state("demo-1", reviewed_head=head, merged_sha=head)
    assert not desk(url, "inspect")[1]["data"]["review"]
    findings.save(
        p.store.bead_dir("demo-1"), findings.Review("demo-1", 1, head=head, reviewer="Alice")
    )
    assert desk(url, "inspect")[1]["data"]["review"]["reviewer"] == "Alice"
    (p.cfg.primary / "README.md").write_text("edited")
    assert not desk(url, "inspect")[1]["data"]["review"]


def test_mobile_idea_fits_three_lines_without_cutting_off_text(workspace):
    page, data, _ = workspace
    data["empty"] = True
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("https://preview.invalid/")
    box = page.get_by_label("Project idea")
    box.fill("Build a spending dashboard for my household. Show trends and help us stay on budget.")
    assert box.evaluate("el=>el.scrollHeight<=el.clientHeight")
