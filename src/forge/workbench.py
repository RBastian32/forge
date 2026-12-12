"""Explicit project checks, local Git history and reviewed static deployments."""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

from forge import findings, gate, github, gitops, preview, service, studio, visual
from forge.api import Project, Result
from forge.records import read_json, write_json_atomic

SOURCE = studio.WEB | {".py", ".md", ".rs", ".go", ".java", ".swift", ".sh", ".sql", ".mjs"}
MAX_SITE = 128 * 1024 * 1024


def build_folder(home: Path) -> Path | None:
    return next((home / r for r in preview.ROOTS if preview._version(home / r, "index.html")), None)


def package(home: Path, dest: Path) -> dict[str, str]:
    root = build_folder(home)
    if not root:
        raise ValueError("Build the site on disk first.")
    files: dict[str, str] = {}
    total = 0
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "node_modules"]
        for name in names:
            rel = str((Path(folder) / name).relative_to(root))
            if not preview._version(root, rel):
                continue
            with preview._file(root, rel) as stream:
                data = stream.read()
            total += len(data)
            if total > MAX_SITE or len(files) >= 4096:
                raise ValueError("Use a build below 128 MiB with at most 4096 files.")
            path = dest / rel
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
            files[rel] = hashlib.sha256(data).hexdigest()
    if "index.html" not in files:
        raise ValueError("No entry page in the build.")
    return files


def netlify(path: Path, site: str, prod: bool) -> str:
    if not shutil.which("netlify"):
        raise ValueError("Install the Netlify CLI and sign in with netlify login.")
    proc = subprocess.run(
        [
            "netlify",
            "deploy",
            "--dir",
            str(path),
            "--site",
            site,
            "--no-build",
            "--json",
            *(["--prod"] if prod else []),
        ],
        cwd=path.parent,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=180,
    )
    if proc.returncode:
        raise ValueError("Netlify failed. Check your sign-in and site ID.")
    out = json.loads(proc.stdout)
    url = str(out.get("url" if prod else "deploy_url") or out.get("deploy_url") or "")
    if not url.startswith("https://"):
        raise ValueError("Check the Netlify dashboard for the deployment URL.")
    return url


def release(home: Path, body: dict[str, Any]) -> Result:
    site = str(body.get("site", "")).strip()
    prod = body.get("prod")
    if not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9-]{0,99}", site) or type(prod) is not bool:
        raise ValueError("Enter your Netlify site ID and choose a destination.")
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "public"
        files = package(home, dest)
        digest = studio.digest(json.dumps([site, prod, files], sort_keys=True))
        if body["verb"] == "manifest":
            return Result(True, data=dict(files=sorted(files), digest=digest))
        if body.get("digest") != digest:
            raise ValueError("Review these files and the destination again before deploying.")
        return Result(True, "Deployed", data=dict(url=netlify(dest, site, prod)))


def capture(home: Path, folder: Path, report: dict[str, Any]) -> None:
    if not build_folder(home):
        return
    errors: list[str] = []
    try:
        pw = importlib.import_module("playwright.sync_api")
    except ImportError:
        report["visual"] = "Install Forge with the visual extra to capture layouts."
        return
    binary = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
    try:
        with tempfile.TemporaryDirectory() as tmp, pw.sync_playwright() as driver:
            package(home, Path(tmp))
            browser = driver.chromium.launch(
                executable_path=binary,
                channel=None if binary else "chrome",
                headless=True,
                chromium_sandbox=True,
            )
            try:
                for label, size in visual.SIZES.items():
                    problems: list[str] = []
                    data = visual._capture(
                        browser,
                        Path(tmp).resolve(),
                        dict(path="/", steps=[]),
                        size,
                        problems,
                        report.setdefault("design", {}).setdefault(label, {}),
                    )
                    report[label] = not problems
                    errors.extend(label + " · " + e for e in problems)
                    visual._save(folder / (label + ".png"), data)
            finally:
                browser.close()
    except (OSError, ValueError, pw.Error) as exc:
        errors.append(str(exc)[:240])
    report["visual"] = "\n".join(errors)[:800]


def versions(home: Path) -> list[dict[str, str]]:
    rows = gitops.out(home, "log", "-30", "--first-parent", "--format=%H%x09%at%x09%s")
    return [
        dict(zip(("id", "date", "title"), line.split("\t", 2), strict=False))
        for line in rows.splitlines()
    ]


def source_files(home: Path) -> list[str]:
    return [
        f
        for f in gitops.git(home, "ls-files", "-z").stdout.split("\0")
        if f
        and Path(f).suffix.lower() in SOURCE
        and not any(p.startswith(".") or p in studio.IGNORED for p in Path(f).parts)
    ]


def duplicate(project: Project, head: str, body: dict[str, Any]) -> Result:
    from forge import registry
    from forge.setup.init import init
    from forge.ui import _prefix

    name = str(body.get("name", "")).strip()
    target = Path(str(body.get("folder", ""))).expanduser()
    home = project.cfg.primary
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}", name):
        raise ValueError("Give the copy a new name.")
    if (
        not target.is_absolute()
        or target.exists()
        or target.resolve().is_relative_to(home.resolve())
    ):
        raise ValueError("Choose a new folder outside the original project.")
    slug = re.sub("[^a-z0-9]+", "-", name.lower()).strip("-")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        archive = Path(tmp) / "copy.tar"
        gitops.git(home, "archive", "--format=tar", "-o", str(archive), head)
        root = Path(tmp) / "source"
        root.mkdir()
        with tarfile.open(archive) as bundle:
            for item in bundle:
                if item.name.split("/")[0] in {".git", ".beads", ".forge", "forge.toml"}:
                    continue
                if not (item.isreg() or item.isdir()):
                    raise ValueError("Linked files cannot be duplicated.")
                bundle.extract(item, root, filter="data")
        root.rename(target)
    cfg = project.cfg
    made = init(
        target,
        name=slug,
        prefix=_prefix(name),
        human=cfg.project.human,
        mode="local",
        github="off",
        use_uv=cfg.project.setup.startswith("uv "),
        gate=cfg.project.gate,
    )
    if not made.ok:
        return made
    key = next(p["key"] for p in registry.known() if p["path"] == str(target.resolve()))
    return Result(True, "Created a local copy.", data=dict(key=key))


def restore(home: Path, head: str, version: str) -> None:
    if gitops.out(home, "status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("Save or move local changes and new files before restoring.")
    if version == head or version not in {row["id"] for row in versions(home)}:
        raise ValueError("Select an earlier version from the timeline.")
    if not gitops.ok(
        home, "diff", "--quiet", head, version, "--", "forge.toml", ".forge", ".beads"
    ):
        raise ValueError("This version has different Forge settings. Restore app changes only.")
    patch = subprocess.run(
        ["git", "diff", "--binary", "--no-ext-diff", "--no-textconv", head, version],
        cwd=home,
        capture_output=True,
        check=True,
    ).stdout
    proc = subprocess.run(
        ["git", "apply", "--index", "--whitespace=nowarn", "-"],
        cwd=home,
        input=patch,
        capture_output=True,
    )
    if proc.returncode:
        raise ValueError("Unable to apply the selected version cleanly.")
    gitops.git(home, "commit", "-m", "Restore " + version[:10])


def changed_files(home: Path) -> list[str]:
    files = gitops.git(home, "diff", "--name-only", "--no-renames", "-z", "HEAD").stdout
    return [f for f in files.split("\0") if f and not f.startswith(gitops.IGNORED_DIRS)]


def tracked_stamp(home: Path) -> str:
    names = gitops.git(home, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    changes = hashlib.sha256()
    for name in names.stdout.split("\0"):
        if name and not name.startswith((".forge/", ".beads/")):
            changes.update(os.fsencode(name) + b"\0")
            try:
                st = (home / name).lstat()
                changes.update(str((st.st_size, st.st_mtime_ns, st.st_ctime_ns)).encode())
            except FileNotFoundError:
                changes.update(b"missing")
    return changes.hexdigest()


def recorded_review(project: Project, head: str) -> dict[str, str]:
    """Only describe a review attached to this merged task, never infer it from a gate."""
    for event in reversed(project.store.events_so_far()):
        if event.get("type") != "merge" or event.get("sha") != head:
            continue
        bead = str(event.get("bead", ""))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", bead):
            break
        record = project.store.bead_state(bead)
        review = findings.latest(project.store.bead_dir(bead))
        if (
            record.get("merged_sha") == head
            and review
            and review.head
            and review.head == record.get("reviewed_head")
            and not gitops.dirty_files(project.cfg.primary, untracked=True)
        ):
            return dict(bead=bead, reviewer=review.reviewer or "Reviewer", summary=review.summary)
        break
    return {}


def checked_report(project: Project, head: str) -> dict[str, Any]:
    home = project.cfg.primary
    report = read_json(project.cfg.state_dir / "health.json", {}) or {}
    if report and (
        report.get("head") != head
        or report.get("stamp") != studio.inputs(home)
        or report.get("tracked") != tracked_stamp(home)
    ):
        return {}
    return dict(report)


def action(project: Project, body: dict[str, Any]) -> Result:
    cfg = project.cfg
    home = cfg.primary
    folder = cfg.state_dir / "captures"
    head = gitops.head(home)
    verb = body.get("verb")
    if verb in ("memory", "remember"):
        from forge import notebook

        if verb == "remember":
            notebook.save(cfg, body)
        data = notebook.describe(cfg)
        recent = checked_report(project, head)
        data["verified"] = (
            head if recent.get("passed") and not gitops.dirty_files(home, untracked=True) else ""
        )
        data["review"] = recorded_review(project, head)
        return Result(True, data=data)
    if verb == "image":
        version = str(body.get("version", ""))
        size = str(body.get("size", ""))
        if not re.fullmatch(r"[0-9a-f]{40,64}", version) or size not in visual.SIZES:
            raise ValueError("Unknown capture.")
        image = folder / version / (size + ".png")
        if image.resolve() != image.absolute() or not image.is_file():
            raise ValueError("No capture for this version.")
        return Result(True, data=dict(png=base64.b64encode(image.read_bytes()).decode()))
    if verb == "file":
        name = str(body.get("file", ""))
        if name not in source_files(home):
            raise ValueError("Choose a tracked source file.")
        f = home / name
        if f.resolve() != f.absolute() or f.stat().st_size > 512 * 1024 or not f.is_file():
            raise ValueError("Choose a regular source file under 512 KiB.")
        return Result(True, data=dict(text=f.read_text()))
    if verb == "code":
        return Result(True, data=dict(files=source_files(home)))
    if verb in ("manifest", "deploy"):
        return release(home, body)
    if verb in ("save", "restore", "duplicate", "github"):
        if head != body.get("head") or gitops.current_branch(home) != cfg.project.base:
            raise ValueError("The project version changed. Reopen this panel on the base branch.")
        if service._lock_held(cfg):
            raise ValueError("Stop the team before changing a project version.")
        if verb == "duplicate":
            return duplicate(project, head, body)
        if verb == "github":
            if body.get("confirm") != "private" or github.has_origin(home):
                raise ValueError("Confirm private GitHub creation for a project without a remote.")
            return github.create(project, visibility="private")
        if verb == "save":
            if not gitops.ok(home, "diff", "--cached", "--quiet"):
                raise ValueError("Commit or unstage manually staged changes first.")
            paths = changed_files(home)
            if not paths or ("stamp" in body and body["stamp"] != tracked_stamp(home)):
                raise ValueError("Changes have moved on. Reopen History to review them.")
            gitops.git(
                home,
                "--literal-pathspecs",
                "commit",
                "--only",
                "-m",
                "Save workspace changes",
                "--",
                *paths,
            )
        else:
            restore(home, head, str(body.get("version", "")))
        head = gitops.head(home)
    elif verb not in ("inspect", "check"):
        raise ValueError("Unknown project action.")
    state = cfg.state_dir / "health.json"
    if verb == "check":
        before = tracked_stamp(home)
        result = gate.run_gate(cfg.project.gate, home, timeout=180)
        if before != tracked_stamp(home):
            raise ValueError("Project changed during checks. Run again.")
        stamp = studio.inputs(home)
        dirty = bool(gitops.dirty_files(home, untracked=True))
        report: dict[str, Any] = dict(
            passed=result.passed,
            summary=result.summary(),
            log=result.tail,
            at=time.time(),
            head=head,
            stamp=stamp,
            tracked=before,
        )
        folder.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            if result.passed:
                capture(home, Path(tmp), report)
            if gitops.head(home) != head or studio.inputs(home) != stamp:
                raise ValueError("Project changed while checking. Run again.")
            if not dirty:
                for png in Path(tmp).glob("*.png"):
                    visual._save(folder / head / png.name, png.read_bytes())
                    report["picture"] = head
        write_json_atomic(state, report)
    report = checked_report(project, head)
    rows = versions(home)
    pictures = [r["id"] for r in rows if (folder / r["id"] / "desktop.png").is_file()]
    return Result(
        True,
        data=dict(
            head=head,
            versions=rows,
            pictures=pictures,
            health=report,
            review=recorded_review(project, head),
            changed=changed_files(home),
            stamp=tracked_stamp(home),
            remote=github.has_origin(home),
        ),
    )
