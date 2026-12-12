"""Five one-pass app builds. Replay is offline. Only --live starts model sessions."""

from __future__ import annotations

import argparse
import importlib
import json
import re
import shutil
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from forge import config, engines, visual
from forge.engines.base import SessionSpec
from forge.env import clean_env
from forge.records import write_json_atomic
from forge.runner import run_session

CASES = {
    "finance": (
        "Build a household spending dashboard. Track expenses, show a trend chart and "
        "how much remains of my $1000 budget.",
        "Start with no expenses. Include a chart in #chart. Show remaining budget in #total.",
    ),
    "fitness": (
        "Build a workout tracker where I can log minutes, see my history and track "
        "progress toward a weekly goal.",
        "Start empty. Show total minutes in #total.",
    ),
    "study": (
        "Make me a college study planner. Let me add assignments, check them off and "
        "see what is left.",
        "Use #task for assignment name, #add to submit, a checkbox inside #list per "
        "task and #total for number left. Start empty.",
    ),
    "business": (
        "Build a welcoming site for a neighborhood bakery with a menu, opening hours "
        "and a way to request a cake quote.",
        "Use #menu for menu items, #hours for hours, #email for email, #add for "
        "submitting the quote form and #confirmation for inline confirmation. Simulate "
        "the request locally and label it a demo.",
    ),
    "inventory": (
        "Make a stock manager for a small store. Let me receive and dispatch units of a "
        "product and flag low stock.",
        "Start at zero. #remove dispatches the entered amount. #total shows units on "
        "hand. Never allow negative stock.",
    ),
}


def prompt(key: str) -> str:
    request, contract = CASES[key]
    if key in ("finance", "fitness", "inventory"):
        contract += " Use a numeric #amount input and #add button. No other field is required."
    return (
        request
        + "\n"
        + contract
        + """
Build a complete, polished, responsive single-file HTML app. Inline CSS and vanilla JS only.
No external resources, network, navigation or uploads. Save changes across reloads in
localStorage. Use accessible labeled controls, legible typography and a distinct visual
identity. The #total element, if present, contains only the current number, no label.
Return only the HTML from <!doctype html> through </html>. Keep it under 4500 tokens."""
    )


def generate(folder: Path, key: str) -> dict[str, Any]:
    page = folder / "index.html"
    if page.exists():
        raise FileExistsError(page)
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        cfg = config.from_dict(
            {"project": {"bead_prefix": "app", "human": "tester"}, "ship": {"mode": "local"}}, home
        )
        cfg = replace(
            cfg,
            tools=replace(cfg.tools, classifier=[]),
            sandbox=replace(cfg.sandbox, mcp=False),
            engines=replace(cfg.engines, claude=replace(cfg.engines.claude, lean=True)),
        )
        engine = engines.get("claude")
        route = config.Route("claude", "claude-sonnet-5-5", "medium")
        spec = SessionSpec(
            key,
            "classifier",
            key,
            prompt(key),
            route,
            home,
            cfg,
            home / "engine",
            max_turns=1,
            max_usd=1.0,
        )
        result = run_session(
            engine,
            engine.launch(spec),
            session_id=key,
            cwd=home,
            env=clean_env(),
            log_path=home / "events.jsonl",
            header={"kind": "product-benchmark"},
            timeout=190,
            kill_grace=3,
        )
        t = result.totals
        cost, source = engine.cost(t, route, cfg)
        content = t.result_text or t.last_text
        match = re.search(r"(?is)(?:<!doctype html>\s*)?<html\b.*?</html>", content)
        success = bool(match and not result.exit_code and not t.is_error)
        if success and match:
            with page.open("x") as f:
                f.write(match.group())
        return dict(
            model=t.model or route.model,
            seconds=round(result.wall_seconds, 2),
            generated=success,
            cost_usd=cost,
            cost_source=source,
            output_tokens=t.output_tokens,
            input_tokens=t.context_tokens,
            tools=t.tools,
            manual_edits=0,
            exit_code=result.exit_code,
            reason="" if success else t.subtype or "no complete HTML",
        )


def exercise(page: Any, key: str) -> None:
    def check(amount: int) -> None:
        text = page.locator("#total").inner_text()
        if float(re.sub(r"[$,\s]", "", text)) != amount:
            raise ValueError(f"Expected {amount} in total, got {text[:40]}")

    if key == "business":
        for selector in ("#menu", "#hours"):
            if not page.locator(selector).inner_text().strip():
                raise ValueError("Missing " + selector)
        for field in page.locator("input[required]:not(#email)").all():
            if field.get_attribute("type") == "date":
                from datetime import date, timedelta

                field.fill((date.today() + timedelta(days=30)).isoformat())
            elif field.get_attribute("type") in (None, "text"):
                field.fill("Alex Baker")
        page.fill("#email", "customer@example.com")
        page.click("#add")
        page.locator("#confirmation").wait_for(state="visible")
        if not page.locator("#confirmation").inner_text().strip():
            raise ValueError("Missing confirmation")
        return
    if key == "study":
        page.fill("#task", "Read chapter seven")
        page.click("#add")
        check(1)
        page.locator("#list input[type=checkbox]").first.check()
        expected = 0
    else:
        page.fill("#amount", "37")
        page.click("#add")
        check(963 if key == "finance" else 37)
        page.fill("#amount", "12")
        page.click("#remove" if key == "inventory" else "#add")
        expected = {"finance": 951, "fitness": 49, "inventory": 25}[key]
        if key == "finance":
            page.locator("#chart").wait_for(state="visible")
    check(expected)
    page.reload()
    check(expected)
    if key == "inventory":
        page.fill("#amount", "26")
        if page.locator("#remove").is_enabled():
            page.click("#remove")
        check(25)
        page.reload()
        check(25)
    if key == "study" and "Read chapter seven" not in page.locator("#list").inner_text():
        raise ValueError("Completed task missing after reload")


def evaluate(folder: Path, key: str) -> dict[str, Any]:
    pw = importlib.import_module("playwright.sync_api")
    result = {}
    with pw.sync_playwright() as driver:
        binary = shutil.which("chromium") or shutil.which("google-chrome")
        browser = driver.chromium.launch(
            executable_path=binary, channel=None if binary else "chrome", chromium_sandbox=True
        )
        try:
            for label, (w, h) in visual.SIZES.items():
                errors: list[str] = []
                ctx = browser.new_context(
                    viewport={"width": w, "height": h},
                    service_workers="block",
                    accept_downloads=False,
                    locale="en-US",
                )
                ctx.route_web_socket("**/*", lambda ws: ws.close())

                def serve(route: Any) -> None:
                    if route.request.url == visual.ORIGIN + "/":
                        route.fulfill(
                            content_type="text/html",
                            body=(folder / "index.html").read_bytes(),
                            headers={
                                "Content-Security-Policy": "default-src 'none'; "
                                "script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                "img-src data:; form-action 'none'"
                            },
                        )
                    else:
                        route.abort()

                ctx.route("**/*", serve)
                page = ctx.new_page()
                page.on("pageerror", lambda exc, log=errors: log.append(str(exc)[:200]))
                page.set_default_timeout(2200)
                functional = layout = False
                audit = {}
                start = time.monotonic()
                try:
                    page.goto(visual.ORIGIN + "/")
                    layout = page.evaluate(
                        "document.documentElement.scrollWidth<=innerWidth+1 && "
                        "!!document.body.innerText.trim()"
                    )
                    from forge import design

                    audit = design.audit(
                        page, page.screenshot(path=folder / (label + ".png"), animations="disabled")
                    )
                    exercise(page, key)
                    functional = not errors
                    layout = layout and page.evaluate(
                        "document.documentElement.scrollWidth<=innerWidth+1"
                    )
                except (pw.Error, ValueError, AssertionError) as exc:
                    errors.append(str(exc)[:240])
                finally:
                    ctx.close()
                result[label] = dict(
                    functional=functional,
                    layout=layout,
                    errors=errors,
                    design=audit,
                    check_seconds=round(time.monotonic() - start, 2),
                )
        finally:
            browser.close()
    return result


def run(root: Path, *, live: bool = False) -> dict[str, Any]:
    if live:
        root.mkdir(parents=True, exist_ok=False)
    results = {}
    for key in CASES:
        folder = root / key
        if live:
            folder.mkdir()
            record = generate(folder, key)
            write_json_atomic(folder / "generation.json", record)
        else:
            record = json.loads((folder / "generation.json").read_text())
        checks = evaluate(folder, key) if record["generated"] else {}
        results[key] = {**record, "checks": checks}
        print(key, json.dumps(results[key]), flush=True)
        write_json_atomic(root / "results.json", results)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--live", action="store_true", help="Use five Claude calls capped at $1 each"
    )
    args = parser.parse_args()
    output = run(args.folder, live=args.live)
    raise SystemExit(
        int(
            not all(
                r["generated"]
                and all(c["functional"] and c["layout"] for c in r["checks"].values())
                for r in output.values()
            )
        )
    )
