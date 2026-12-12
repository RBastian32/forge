"""Check a local web build at desktop and mobile sizes in a clean Chromium context."""

from __future__ import annotations

import argparse
import importlib
import io
import json
import mimetypes
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from forge.api import Result

ORIGIN = "https://preview.invalid"
SIZES = {"desktop": (1440, 900), "mobile": (390, 844)}
STEPS = ({"click"}, {"fill", "value"}, {"expect", "text"})


def read(path: Path) -> tuple[Path, list[dict[str, Any]]]:
    data = json.loads(path.read_text())
    if (
        not isinstance(data, dict)
        or set(data) != {"root", "cases"}
        or not isinstance(data["root"], str)
    ):
        raise ValueError("Expected a root directory and a list of cases")
    base = path.parent.resolve()
    root = (base / data["root"]).resolve()
    if root == base or not root.is_relative_to(base) or not root.is_dir():
        raise ValueError("root must be a static build directory below the manifest")
    cases = data["cases"]
    if not isinstance(cases, list) or not cases:
        raise ValueError("Provide one or more cases")
    names = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"name", "path", "steps"}:
            raise ValueError("Each case needs name, path and steps")
        name, route, steps = case["name"], case["path"], case["steps"]
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[\w-]{1,64}", name)
            or name.casefold() in names
        ):
            raise ValueError("Each case needs a unique filename-safe name")
        names.add(name.casefold())
        if (
            not isinstance(route, str)
            or not route.startswith("/")
            or route.startswith("//")
            or ".." in unquote(route).split("/")
            or "\\" in route
            or not route.isprintable()
        ):
            raise ValueError(f"{name} needs a local path starting with /")
        if not isinstance(steps, list) or not steps:
            raise ValueError(f"{name} needs interaction or assertion steps")
        for step in steps:
            if (
                not isinstance(step, dict)
                or set(step) not in STEPS
                or any(
                    not isinstance(v, str) or (k != "value" and not v.strip())
                    for k, v in step.items()
                )
            ):
                raise ValueError(f"{name} needs a click, fill with value, or expect with text")
    return root, cases


def _serve(route: Any, root: Path, errors: list[str]) -> None:
    url = route.request.url
    if url.startswith(ORIGIN + "/") and route.request.method == "GET":
        try:
            filename = unquote(urlsplit(url).path).lstrip("/") or "index.html"
            file = (root / filename).resolve()
            if file.is_dir():
                file = (file / "index.html").resolve()
            if file.is_relative_to(root) and file.is_file():
                mime = mimetypes.guess_type(str(file))[0] or "application/octet-stream"
                route.fulfill(path=str(file), content_type=mime)
                return
        except (ValueError, OSError, RuntimeError):
            pass
    errors.append(f"Unserved request {urlsplit(url).path[:160]}")
    route.abort()


def _capture(
    browser: Any,
    root: Path,
    case: dict[str, Any],
    size: tuple[int, int],
    errors: list[str],
    critique: dict[str, Any] | None = None,
) -> bytes:
    ctx = browser.new_context(
        viewport=dict(zip(("width", "height"), size, strict=True)),
        service_workers="block",
        locale="en-US",
        timezone_id="UTC",
        color_scheme="light",
        reduced_motion="reduce",
        accept_downloads=False,
    )
    try:
        ctx.route("**/*", lambda route: _serve(route, root, errors))
        ctx.route_web_socket("**/*", lambda ws: ws.close())
        page = ctx.new_page()
        page.set_default_timeout(3500)
        page.on("pageerror", lambda exc: errors.append(str(exc)[:320]))
        page.goto(ORIGIN + case["path"], timeout=10000)
        if not case["steps"] and not page.evaluate(
            """() => !!(document.body.innerText.trim() ||
                document.querySelector("img, svg, canvas, video, input, textarea"))"""
        ):
            errors.append("No visible page content")
        for step in case["steps"]:
            if "fill" in step:
                page.locator(step["fill"]).fill(step["value"])
            elif "click" in step:
                page.locator(step["click"]).click()
            else:
                match = page.locator(step["expect"])
                match.wait_for(state="visible")
                expect = importlib.import_module("playwright.sync_api").expect
                expect(match).to_have_text(step["text"], use_inner_text=True, timeout=3500)
                # Playwright's visible state includes elements with opacity zero.
                if not match.evaluate(
                    "el => el.checkVisibility({opacityProperty:true, visibilityProperty:true})"
                ):
                    errors.append(f"Expected visible text in {step['expect']}")
        if not page.url.startswith(ORIGIN + "/"):
            errors.append("Unexpected navigation")
        if page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
            errors.append("Horizontal overflow")
        png = bytes(page.screenshot(animations="disabled", caret="hide", timeout=6000))
        if critique is not None:
            from forge import design

            critique.update(design.audit(page, png))
        return png
    finally:
        ctx.close()


def _save(path: Path, data: bytes) -> None:
    if path.parent.is_symlink():
        raise ValueError(f"Refusing linked output directory {path.parent}")
    path.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    os.replace(tmp.name, path)


def _compare(actual: bytes, expected: Path, diff: Path) -> str:
    if expected.is_symlink() or expected.parent.is_symlink() or not expected.is_file():
        return f"Missing baseline {expected.name}. Inspect the capture before using --update."
    image = importlib.import_module("PIL.Image")
    chops = importlib.import_module("PIL.ImageChops")
    with image.open(io.BytesIO(actual)) as current, image.open(expected) as old:
        if current.size != old.size:
            return "Image dimensions changed"
        delta = chops.difference(current.convert("RGB"), old.convert("RGB"))
        if not delta.getbbox():
            diff.unlink(missing_ok=True)
            return ""
        raw = io.BytesIO()
        delta.save(raw, format="PNG")
        _save(diff, raw.getvalue())
        red, green, blue = delta.split()
        count = (
            old.width * old.height - chops.lighter(chops.lighter(red, green), blue).histogram()[0]
        )
        return f"{count} pixels changed. See {diff}"


def run(path: Path, *, update: bool = False) -> Result:
    try:
        root, cases = read(path)
        playwright = importlib.import_module("playwright.sync_api")
        importlib.import_module("PIL.Image")
    except ImportError:
        return Result.fail(
            "Install Chrome and run uv tool install --editable '.[visual]'.",
            2,
        )
    except (ValueError, OSError) as exc:
        return Result.fail(str(exc), 2)
    results = path.parent / "visual-results"
    baseline = path.parent / "visual-baseline"
    if results.is_symlink() or baseline.is_symlink():
        return Result.fail("Refusing linked screenshot directories", 2)
    checks = []
    pending = {}
    lines = []
    binary = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
    try:
        with playwright.sync_playwright() as driver:
            browser = driver.chromium.launch(
                executable_path=binary,
                channel=None if binary else "chrome",
                headless=True,
                chromium_sandbox=True,
            )
            for case in cases:
                for label, size in SIZES.items():
                    name = f"{case['name']}-{label}"
                    errors: list[str] = []
                    target = baseline / f"{name}.png"
                    try:
                        data = _capture(browser, root, case, size, errors)
                        _save(results / target.name, data)
                        if update:
                            pending[target] = data
                        elif problem := _compare(data, target, results / f"{name}-diff.png"):
                            errors.append(problem)
                    except (playwright.Error, AssertionError, ValueError, OSError) as exc:
                        errors.append(str(exc)[:480])
                    lines.append(f"{name} — " + (" · ".join(errors) if errors else "passed"))
                    checks.append(dict(name=name, errors=errors))
            browser.close()
        if any(c["errors"] for c in checks):
            return Result.fail("\n".join(lines), checks=checks)
        for dest, image in pending.items():
            _save(dest, image)
        if update:
            lines.append(f"Updated {len(pending)} baselines in {baseline}")
        return Result(True, "\n".join(lines), data={"checks": checks})
    except (playwright.Error, OSError, ValueError) as exc:
        return Result.fail(str(exc)[:500], 2)


def _command(args: argparse.Namespace) -> Result:
    if args.update:
        from forge import cli

        cli._human_only(args, "visual --update")
    return run(Path(args.project or ".") / args.manifest, update=args.update)


def register(add: Any) -> None:
    parser = add(
        "visual", _command, "Test interactions and compare desktop and mobile screenshots."
    )
    parser.add_argument("manifest", nargs="?", default="visual.json")
    parser.add_argument(
        "--update", action="store_true", help="Approve baselines after all interactions pass"
    )
