import json
from pathlib import Path

import pytest
from setup_fakes import install
from test_app import post
from test_app import served as served
from test_creation import desk
from test_studio import call, request
from test_visual import browser
from test_workspace import workspace as workspace

from forge import brief, lessons, ui

from conftest import git


def test_design_saved_and_reused_across_new_pages(tmp_path, fake_bin):
    install(fake_bin)
    root = tmp_path / "page"
    opts = dict(
        template="website",
        folder=str(root),
        name="Portfolio",
        idea="An editorial portfolio",
        github="off",
    )
    assert ui.new_project(dict(opts, design={"theme": "editorial", "accent": "#cc6622"})).ok
    css = (root / "site/style.css").read_text()
    assert "Georgia" in css and "#cc6622" in css and "--accent" in css
    assert "max-width:100%" in css.replace(" ", "")
    assert "#cc6622" in (root / "docs/brief.md").read_text()
    opts["folder"] = str(tmp_path / "unsafe")
    assert not ui.new_project(dict(opts, design={"theme": "editorial", "accent": "red;body{}"})).ok
    assert not (tmp_path / "unsafe").exists()


def test_health_identifies_visual_issues_and_keeps_them_separate(served):
    browser()
    url, p = served
    site = p.cfg.primary / "site"
    site.mkdir()
    (site / "index.html").write_text(
        '<h1 style="color:#ededed;background:white">Heading</h1><input>'
        '<button style="height:16px;width:18px"></button>'
    )
    report = desk(url, "check")[1]["data"]["health"]
    assert report["passed"]
    for size in ("desktop", "mobile"):
        critique = report["design"][size]
        assert critique["contrast"] and critique["unlabelled"] == 2
        assert critique["smallTargets"] and critique["pixels"] > 0
        assert critique["advice"]


def test_design_refinement_is_draft_first_and_undoable(served):
    url, p = served
    site = p.cfg.primary / "site"
    site.mkdir()
    (site / "index.html").write_text(
        '<link rel="stylesheet" href="style.css"><button id="save">Save</button>'
    )
    css = site / "style.css"
    css.write_text("body{margin:0}")
    info = request(url, engine="design", request="editorial")
    d = call(url, "draft", **info)
    assert d["file"] == "site/style.css" and "Georgia" in d["diff"]
    assert css.read_text() == "body{margin:0}"
    accepted = call(url, "approve", id=d["id"])
    assert "Georgia" in css.read_text()
    call(url, "undo", id=accepted["undo"]["id"])
    assert css.read_text() == "body{margin:0}"


def test_studio_and_developer_keep_preview_and_chat_drafts(workspace):
    page, data, _ = workspace
    page.goto("https://preview.invalid/")
    mode = page.get_by_label("Workspace mode")
    assert mode.input_value() == "studio"
    assert page.get_by_role("button", name="Code", exact=True).is_hidden()
    page.locator("#say").fill("Preserve this text")
    mode.select_option("developer")
    page.get_by_role("button", name="Code", exact=True).wait_for()
    page.get_by_role("button", name="Terminal", exact=True).wait_for()
    assert page.locator("#say").input_value() == "Preserve this text"
    page.reload()
    assert mode.input_value() == "developer"
    mode.select_option("studio")
    page.get_by_role("button", name="Memory", exact=True).wait_for()
    page.set_viewport_size({"width": 360, "height": 780})
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")


def test_memory_is_private_project_specific_and_reaches_briefs(served):
    url, p = served
    root = p.cfg.primary
    lessons.add(p.cfg, "Never lose pending changes")
    (root / "package.json").write_text(
        json.dumps({"dependencies": {"react": "19.0", "some-package": "https://secret"}})
    )
    (root / "src").mkdir()
    (root / "src/app.ts").write_text("export {}")
    git(root, "add", "package.json", "src", ".forge/lessons.md")
    git(root, "commit", "-m", "Support recurring entries")
    version = desk(url, "memory")[1]["data"]["version"]
    data = dict(
        decisions="Offline first",
        preferences="Use green navigation",
        features="Recurring entries",
        debt="Fix roundoff",
    )
    code, result = desk(url, "remember", notes=data, version=version)
    assert code == 200, result
    notes = desk(url, "memory")[1]["data"]
    assert notes["notes"] == data
    assert "Never lose" in str(notes["lessons"])
    assert "react" in notes["dependencies"] and "secret" not in json.dumps(notes)
    assert "Support recurring entries" in str(notes["commits"])
    assert "src" in notes["structure"]
    assert desk(url, "remember", version=version, notes={})[0] == 400
    assert desk(url, "remember", version=notes["version"], notes={"debt": "x" * 9999})[0] == 400
    assert not git(root, "status", "--porcelain")
    bead = p.tracker.create("Test", assignee="Ralph")
    prompt = brief.build(p, bead, brief.Context(role="coder"))
    assert (
        "Offline first" in prompt and "Fix roundoff" in prompt and "Use green navigation" in prompt
    )
    assert desk(url, "remember", version=notes["version"], notes={})[0] == 200
    assert "Offline first" not in brief.build(p, bead, brief.Context(role="coder"))


def test_guided_setup_never_autostarts_provider_cli(served, monkeypatch):
    url, _ = served
    from forge import onboarding

    invoked = []
    monkeypatch.setattr(onboarding, "launch", lambda *a: invoked.append(a))
    result = post(url + "/api/do/onboarding", {"verb": "inspect"})
    assert result[0] == 200
    assert "claude" in result[1]["data"]["tools"]
    assert not invoked
    for task in ["agy", "other", "claude;echo bad"]:
        assert (
            post(url + "/api/do/onboarding", dict(verb="login", tool=task, confirm=True))[0] == 400
        )
    assert post(url + "/api/do/onboarding", dict(verb="login", tool="claude"))[0] == 400
    assert not invoked
    assert (
        post(url + "/api/do/onboarding", dict(verb="login", tool="claude", confirm=True))[0] == 200
    )
    assert len(invoked) == 1


def test_desktop_build_and_windows_entry_points():
    root = Path(__file__).parents[1]
    assert (root / "scripts/build_desktop.py").is_file()
    assert "wsl.exe" in (root / "scripts/Forge-Windows.ps1").read_text()


def test_design_reference_stays_in_browser(workspace):
    page, data, sent = workspace
    data["empty"] = True
    page.goto("https://preview.invalid/")
    page.locator("#idea").fill("An editorial portfolio")
    page.get_by_text("Design settings", exact=True).click()
    page.get_by_label("Theme", exact=True).select_option("editorial")
    import base64

    png = page.evaluate("""() => {
        const c=document.createElement('canvas'),ctx=c.getContext('2d');
        ctx.fillStyle='#ac3322';ctx.fillRect(0,0,300,150);
        return c.toDataURL().split(',')[1];
    }""")
    page.get_by_label("Reference image").set_input_files(
        dict(name="example.png", mimeType="image/png", buffer=base64.b64decode(png))
    )
    page.wait_for_function('document.querySelector("#accent").value==="#ac3322"')
    page.get_by_label("Project name").fill("Site")
    page.get_by_role("button", name="Create project").click()
    page.get_by_text("Try again").wait_for()
    assert sent[0][1]["design"] == dict(theme="editorial", accent="#ac3322")
    assert "example.png" not in json.dumps(sent) and png not in json.dumps(sent)


def test_signed_updates_reject_corruption_and_rollback(tmp_path):
    import subprocess
    import sys

    from forge import desktop_update as updates

    script = Path(__file__).parents[1] / "scripts/build_desktop.py"
    if sys.platform != "darwin":
        pytest.skip("Mac packages")
    keys = tmp_path / "keys"

    def package(seq):
        subprocess.run(
            [
                sys.executable,
                str(script),
                "--key-dir",
                str(keys),
                "--update",
                str(tmp_path),
                "--sequence",
                str(seq),
            ],
            check=True,
        )

    package(1)
    public = keys / "public.pem"
    bundle = tmp_path / "forge.update"
    old = bundle.read_bytes()
    installed = tmp_path / "installed"
    path = updates.install(bundle, public, installed)
    assert (path / "forge/ui.py").exists()
    package(2)
    new = bundle.read_bytes()
    bundle.write_bytes(new[:-40] + b"x" * 40)
    with pytest.raises(ValueError):
        updates.install(bundle, public, installed)
    assert updates.current(installed) == path
    bundle.write_bytes(new)
    latest = updates.install(bundle, public, installed)
    assert latest != path
    bundle.write_bytes(old)
    with pytest.raises(ValueError):
        updates.install(bundle, public, installed)
    assert updates.current(installed) == latest


def test_windows_env_is_scoped_to_forge_install(tmp_path):
    import os
    import subprocess

    script = (Path(__file__).parents[1] / "scripts/Forge-Windows.ps1").read_text()
    bash = script.split("@'\n", 1)[1].split("\n'@", 1)[0]
    tools = tmp_path / ".local/bin"
    tools.mkdir(parents=True)
    exe = tmp_path / ".local/share/forge/venv/bin/forge"
    exe.parent.mkdir(parents=True)
    uv = tools / "uv"
    uv.write_text('#!/bin/bash\ntest "$UV_PROJECT_ENVIRONMENT/bin/forge" = "' + str(exe) + '"\n')
    uv.chmod(0o755)
    exe.write_text('#!/bin/bash\necho "env=${UV_PROJECT_ENVIRONMENT:-unset}"\ncommand -v forge\n')
    exe.chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", bash],
        cwd=tmp_path,
        env=dict(os.environ, HOME=str(tmp_path)),
        capture_output=True,
        text=True,
    )
    assert result.stdout.splitlines() == ["env=unset", str(exe)]


def test_theme_swatch_always_matches_default_or_custom(workspace):
    page, data, _ = workspace
    data["empty"] = True
    page.goto("https://preview.invalid/")
    page.locator("#idea").fill("Build a dashboard")
    page.get_by_text("Design settings", exact=True).click()
    assert page.locator("#accent").input_value() == "#224fa5"
    page.get_by_label("Theme", exact=True).select_option("midnight")
    assert page.locator("#accent").input_value() == "#9de1ca"
    page.locator("#accent").fill("#112233")
    page.get_by_label("Theme", exact=True).select_option("editorial")
    assert page.locator("#accent").input_value() == "#112233"
    page.get_by_role("button", name="Reset accent").click()
    assert page.locator("#accent").input_value() == "#923d24"


def test_memory_ignores_linked_files_and_rejects_linked_writes(served, tmp_path):
    from forge import notebook

    url, p = served
    data = desk(url, "memory")[1]["data"]
    file = tmp_path / "external.json"
    file.write_text('{"features":"external content"}')
    notes = p.cfg.state_dir / "memory.json"
    notes.parent.mkdir(exist_ok=True, parents=True)
    notes.symlink_to(file)
    assert notebook.context(p.cfg) == ""
    assert desk(url, "remember", version=data["version"], notes={"features": "test"})[0] == 400
    assert notes.is_symlink()


def test_terminal_refuses_unknown_project(served, monkeypatch):
    from forge import onboarding

    url, _ = served
    invoked = []
    monkeypatch.setattr(onboarding, "launch", lambda *a: invoked.append(a))
    req = dict(project="stale-project", verb="terminal", confirm=True)
    assert post(url + "/api/do/onboarding", req)[0] == 400
    assert not invoked


def test_updated_runtime_keeps_worker_version_without_environment(tmp_path):
    from forge import desktop_update

    source = tmp_path / "signed runtime"
    pkg = Path("lib/python3.13/site-packages/forge")
    (source / pkg).mkdir(parents=True)
    (source / pkg / "ui.py").write_text("original")
    edition = tmp_path / "updates/105"
    (edition / "forge").mkdir(parents=True)
    (edition / "forge/ui.py").write_text("updated")
    root = tmp_path / "runtimes"
    initial = desktop_update.runtime(source, root, 100, None)
    updated = desktop_update.runtime(source, root, 100, edition)
    assert initial != updated and initial != source
    assert (updated / pkg / "ui.py").read_text() == "updated"
    assert (initial / pkg / "ui.py").read_text() == "original"
    assert (source / pkg / "ui.py").read_text() == "original"
    assert desktop_update.runtime(source, root, 100, edition) == updated


def test_memory_recalls_checked_version_and_hides_outdated_status(served):
    url, p = served
    assert not desk(url, "memory")[1]["data"].get("verified")
    result = desk(url, "check")[1]["data"]
    assert result["health"]["passed"]
    status = desk(url, "memory")[1]["data"]
    assert status["verified"] == result["head"]
    (p.cfg.primary / "extra.txt").write_text("changed")
    assert not desk(url, "memory")[1]["data"]["verified"]


def test_design_audit_supports_a_default_white_canvas(served):
    browser()
    url, p = served
    site = p.cfg.primary / "site"
    site.mkdir()
    (site / "index.html").write_text('<h1 style="color:#eeeeee">Hard to see</h1>')
    report = desk(url, "check")[1]["data"]["health"]
    assert report["design"]["mobile"]["contrast"] == 1


def test_audit_detects_chart_text_that_shrinks_on_phones(served):
    browser()
    url, p = served
    site = p.cfg.primary / "site"
    site.mkdir()
    (site / "index.html").write_text("""<h1>Trend</h1>
    <svg style="width:100%;max-width:700px" viewBox="0 0 700 160">
      <text x="5" y="40" font-size="16">January</text></svg>""")
    report = desk(url, "check")[1]["data"]["health"]
    assert report["design"]["mobile"]["tinyLabels"] == 1
    assert report["design"]["desktop"]["tinyLabels"] == 0
    assert "chart" in str(report["design"]["mobile"]["advice"])


def test_a_rejected_package_does_not_suppress_feed_checks(monkeypatch, tmp_path):
    import io
    import os

    from forge import desktop_update as upd

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", os.environ["PATH"])
    monkeypatch.setenv("FORGE_DESKTOP", "1")
    monkeypatch.setattr(upd, "__file__", str(tmp_path / "bootstrap.py"))
    monkeypatch.setattr(upd, "runtime", lambda *a: tmp_path)
    monkeypatch.setattr(upd.os, "execv", lambda *a: None)
    monkeypatch.setattr(upd.os, "chdir", lambda *a: None)
    feed = "https://example.invalid/forge.update"
    requested = []

    def download(url, timeout):
        requested.append(url)
        return io.BytesIO(b"bad")

    monkeypatch.setattr(upd.urllib.request, "urlopen", download)
    (tmp_path / "channel.json").write_text(json.dumps(dict(id="test", sequence=24, feed=feed)))
    folder = tmp_path / "Library/Application Support/Forge/updates"
    folder.mkdir(parents=True)
    (folder / "forge.update").write_bytes(b"bad!")
    upd.bootstrap()
    upd.bootstrap()
    assert feed in requested


def test_connections_reflect_required_tools_without_probing(project, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    from forge import onboarding
    from forge.setup import doctor

    cfg = replace(project.cfg, ship=replace(project.cfg.ship, mode="pr"))
    monkeypatch.setattr(onboarding.shutil, "which", lambda _: None)
    expected = {c["name"].removeprefix("tool ") for c in doctor.tool_checks(cfg) if c["required"]}
    data = onboarding.action(SimpleNamespace(cfg=cfg), {"verb": "inspect"}).data
    assert "gh" in expected
    assert all(data["tools"][key]["required"] == (key in expected) for key in data["tools"])
    assert "Codex and GitHub are optional" not in ui.page()
