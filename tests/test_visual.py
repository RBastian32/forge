"""Local browser contracts use a disposable site, never the user's browser."""

import json
import shutil
from pathlib import Path

import pytest


def spec(tmp_path):
    (tmp_path / "site").mkdir()
    (
        tmp_path / "site/index.html"
    ).write_text("""<!doctype html><style>body{background:white}</style>
    <label>Name<input id="name"></label>
    <button onclick="document.querySelector('output').textContent='Hi '+
    document.querySelector('input').value">Go</button><output></output>""")
    path = tmp_path / "visual.json"
    path.write_text(
        json.dumps(
            {
                "root": "site",
                "cases": [
                    {
                        "name": "hello",
                        "path": "/",
                        "steps": [
                            {"fill": "#name", "value": "Sam"},
                            {"click": "button"},
                            {"expect": "output", "text": "Hi Sam"},
                        ],
                    }
                ],
            }
        )
    )
    return path


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "../bad"},
        {"path": "https://example.org"},
        {"steps": [{"fetch": "x"}]},
        {"path": "/../escape"},
        {"steps": []},
        {"name": "."},
    ],
)
def test_refuses_invalid_browser_contracts(tmp_path, bad):
    from forge.visual import read

    path = spec(tmp_path)
    data = json.loads(path.read_text())
    data["cases"][0].update(bad)
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        read(path)


def browser():
    pytest.importorskip("playwright.sync_api")
    pytest.importorskip("PIL")
    if not (
        Path("/Applications/Google Chrome.app").exists()
        or shutil.which("google-chrome")
        or shutil.which("chromium")
    ):
        pytest.skip("requires Chrome")


def test_compare_baselines_and_exercise_real_interaction(tmp_path):
    browser()
    from forge.visual import run

    path = spec(tmp_path)
    assert not run(path).ok
    assert not (tmp_path / "visual-baseline").exists()
    created = run(path, update=True)
    assert created.ok, created.message
    assert {p.name for p in (tmp_path / "visual-baseline").glob("*.png")} == {
        "hello-mobile.png",
        "hello-desktop.png",
    }
    assert run(path).ok
    page = tmp_path / "site/index.html"
    page.write_text(page.read_text().replace("white", "salmon"))
    result = run(path)
    assert not result.ok and "pixels" in result.message and len(result.data["checks"]) == 2
    assert (tmp_path / "visual-results/hello-mobile-diff.png").exists()
    page.write_text(page.read_text().replace("Hi ", "Bye "))
    saved = (tmp_path / "visual-baseline/hello-mobile.png").read_bytes()
    failed = run(path, update=True)
    assert not failed.ok and "Hi Sam" in failed.message
    assert (tmp_path / "visual-baseline/hello-mobile.png").read_bytes() == saved


def test_browser_detects_overflow_and_script_errors(tmp_path):
    browser()
    from forge.visual import run

    path = spec(tmp_path)
    page = tmp_path / "site/index.html"
    page.write_text(
        page.read_text()
        + '<div style="width:800px;height:1px"></div><script>throw Error("oops")</script>'
    )
    result = run(path, update=True)
    assert not result.ok and "overflow" in result.message and "oops" in result.message
    assert not (tmp_path / "visual-baseline").exists()


def test_visual_cli_is_registered():
    from forge.cli import build_parser

    args = build_parser().parse_args(["visual", "checks/visual.json", "--update"])
    assert args.update and args.handler


def test_desktop_overview_interactions_and_mobile_layout(project):
    browser()
    from playwright.sync_api import sync_playwright
    from test_workflow import history

    from forge import lessons, ui

    history(project.cfg)
    lessons.add(project.cfg, "Check chart labels")
    data = dict(ui.snapshot(project), app={"projects": []})
    for row in data["overview"]["routes"]:
        if row["work_type"] == "refactor":
            row.update(tokens=900, cached=150)
    with sync_playwright() as pw:
        binary = shutil.which("google-chrome") or shutil.which("chromium")
        engine = pw.chromium.launch(
            channel=None if binary else "chrome", executable_path=binary, chromium_sandbox=True
        )
        page = engine.new_page()
        page.set_default_timeout(2500)
        page.route(
            "**/*",
            lambda route: (
                route.fulfill(json=data)
                if "/api/" in route.request.url
                else route.fulfill(body=ui.page(), content_type="text/html")
            ),
        )
        page.goto("https://preview.invalid/")
        page.locator("#overview").wait_for(state="visible")
        assert "12" in page.locator("#overview").inner_text()
        page.locator("#insights").click()
        page.locator("#workfilter").select_option("refactor")
        assert "refactor" in page.locator("#outcomes").inner_text()
        assert "300 tokens per acceptance" in page.locator("#outcomes").inner_text()
        assert "150 cached" in page.locator("#outcomes").inner_text()
        assert "fix" not in page.locator("#outcomes").inner_text()
        assert "Check chart labels" in page.locator("#drawerbody").inner_text()
        page.keyboard.press("Escape")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("#error").is_hidden()
        engine.close()


def test_hidden_and_contradictory_text_do_not_pass(tmp_path):
    browser()
    from forge.visual import run

    path = spec(tmp_path)
    data = json.loads(path.read_text())
    data["cases"][0]["steps"] = [{"expect": "output", "text": "Saved"}]
    path.write_text(json.dumps(data))
    (tmp_path / "site/index.html").write_text("""<output></output><script>
        document.querySelector('output').innerHTML=innerWidth<500
         ? 'Failed<span hidden>Saved</span>' : 'Not saved';
    </script>""")
    result = run(path, update=True)
    assert not result.ok and all(r["errors"] for r in result.data["checks"])
    assert not (tmp_path / "visual-baseline").exists()


def test_visual_manifest_relative_to_explicit_project(tmp_path, monkeypatch):
    from forge import cli, visual
    from forge.api import Result

    paths = []
    monkeypatch.setattr(
        visual, "run", lambda path, update: paths.append(path) or Result(True, "ok")
    )
    assert cli.main(["visual", "--project", str(tmp_path)]) == 0
    assert paths == [tmp_path / "visual.json"]


def test_transparent_output_or_parent_cannot_pass(tmp_path):
    browser()
    from forge.visual import run

    path = spec(tmp_path)
    data = json.loads(path.read_text())
    data["cases"][0]["steps"] = [{"expect": "output", "text": "Saved"}]
    path.write_text(json.dumps(data))
    (tmp_path / "site/index.html").write_text("""
        <style>
        @media (min-width:600px) { output { opacity:0 } }
        @media (max-width:599px) { section { opacity:0 } }
        </style>
        <h1>Failed</h1><section><output>Saved</output></section>""")
    result = run(path, update=True)
    assert not result.ok
    assert len(result.data["checks"]) == 2
    assert all(check["errors"] for check in result.data["checks"])
    assert not (tmp_path / "visual-baseline").exists()
