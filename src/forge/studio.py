"""Project-local visual edit drafts, checked separately from the live checkout."""

from __future__ import annotations

import difflib
import hashlib
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from forge import element_edits, gate, gitops, preview, webdev
from forge.api import Result
from forge.config import Config
from forge.element_edits import propose
from forge.env import clean_env
from forge.records import read_json, write_json_atomic

LIMIT = 512 * 1024
WEB = {".html", ".htm", ".jsx", ".tsx", ".js", ".ts", ".css", ".vue", ".svelte", ".scss"}
IGNORED = {"node_modules", "__pycache__", "coverage", "vendor", "venv", "target"}


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def safe_file(home: Path, name: str) -> Path:
    parts = name.split("/")
    if not parts or any(not part or part.startswith(".") or part in IGNORED for part in parts):
        raise ValueError("Invalid source path.")
    file = home.joinpath(*parts)
    if file.suffix.lower() not in WEB or file.resolve() != home.resolve().joinpath(*parts):
        raise ValueError("Choose a regular web source file.")
    info = file.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
        raise ValueError("Choose a standalone web source file under 512 KiB.")
    return file


def read(home: Path, name: str) -> str:
    return safe_file(home, name).read_bytes().decode()


def publish(home: Path, name: str, expected: str, replacement: str) -> None:
    file = safe_file(home, name)
    with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as temp:
        tmp = Path(temp.name)
        temp.write(replacement.encode())
    try:
        os.chmod(tmp, stat.S_IMODE(file.stat().st_mode))
        if digest(read(home, name)) != expected:
            raise ValueError("The file changed. Your newer work was kept. Open a fresh preview.")
        os.replace(tmp, file)
    finally:
        tmp.unlink(missing_ok=True)


def inputs(home: Path) -> str:
    """Fingerprint the same regular inputs the gate sees, including new files."""
    signature = hashlib.sha256()
    for folder, dirs, names in os.walk(home):
        base = Path(folder)
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".") and d not in IGNORED and not (base / d).is_symlink()
        )
        signature.update(os.fsencode(base) + b"\0")
        for name in sorted(names):
            if name.startswith(".") or name in IGNORED:
                continue
            st = (base / name).lstat()
            if stat.S_ISREG(st.st_mode):
                signature.update(os.fsencode(name) + b"\0")
                signature.update(
                    str((st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)).encode()
                )
    return signature.hexdigest()


def copy_project(home: Path, dest: Path) -> None:
    """Don't follow links or bring repository metadata, credentials or local state."""
    size = 0

    def skip(directory: str, names: list[str]) -> set[str]:
        nonlocal size
        excluded = set()
        for name in names:
            item = Path(directory) / name
            if name.startswith(".") or name in IGNORED or item.is_symlink():
                excluded.add(name)
            elif item.is_file():
                size += item.stat().st_size
                if size > 300 * 1024 * 1024:
                    raise ValueError("Project exceeds the 300 MiB visual draft limit.")
            elif not item.is_dir():
                excluded.add(name)
        return excluded

    shutil.copytree(home, dest, ignore=skip)
    if (home / "node_modules").is_dir():
        shutil.copytree((home / "node_modules").resolve(), dest / "node_modules", symlinks=True)


def candidates(home: Path, entry: str, vite: bool, target: dict[str, str]) -> dict[str, str]:
    paths = [Path(entry)]
    base = Path("src") if vite else Path(entry).parent
    if (home / base).is_dir():
        for folder, dirs, names in os.walk(home / base):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in IGNORED]
            for name in names:
                if not name.startswith(".") and Path(name).suffix.lower() in WEB:
                    paths.append((Path(folder) / name).relative_to(home))
    words = [s for s in (target["text"], target["selector"].lstrip("#."), "<" + target["tag"]) if s]
    choices = []
    for path in dict.fromkeys(paths):
        try:
            text = read(home, str(path))
        except (OSError, ValueError):
            continue
        if len(text.encode()) > 40000:
            continue
        rank = sum((4 - i) for i, word in enumerate(words) if word in text)
        if rank or path == Path(entry):
            choices.append((rank, str(path), text))
    offered: dict[str, str] = {}
    budget = 55000
    for _, name, text in sorted(choices, reverse=True):
        cost = len(text.encode())
        if cost <= budget and len(offered) < 6:
            offered[name] = text
            budget -= cost
    if not offered:
        raise ValueError("No matching source found. Try a smaller component or use planning chat.")
    return offered


@dataclass
class Draft:
    ident: str
    file: str
    before: str
    after: str
    target: dict[str, str]
    label: str
    fingerprint: str
    base: str
    url: str
    revision: int
    passed: bool
    temp: tempfile.TemporaryDirectory[str]
    root: Path


class Studio:
    def __init__(self, cfg: Config, previews: preview.Previews) -> None:
        self.cfg = cfg
        self.home = cfg.primary
        self.previews = previews
        self.watcher = webdev.Watcher(self.home)
        self.lock = threading.Lock()
        self.draft: Draft | None = None
        self.undo_path = cfg.state_dir / "preview-undo.json"
        self.closed = False
        self.pending: dict[str, Any] | None = None

    def current(self) -> Result:
        managed = self.watcher.current()
        if managed:
            return self.previews.publish(managed)
        return self.previews.status(self.cfg, "main")

    def describe(self) -> dict[str, Any]:
        undo = read_json(self.undo_path, {}) or {}
        return dict(
            pending=self.pending,
            vite=webdev.supported(self.home),
            running=bool(self.watcher.current()),
            problem=self.watcher.problem,
            undo={k: undo[k] for k in ("id", "file")} if undo else None,
        )

    def discard(self) -> None:
        if self.draft:
            self.watcher.reviewing = False
            self.previews.hold(self.draft.url, False)
            self.previews.retire(self.draft.root)
            self.draft.temp.cleanup()
            self.draft = None
            self.pending = None

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self.watcher.stop()
            self.discard()

    def action(self, body: dict[str, Any]) -> Result:
        if not self.lock.acquire(blocking=False):
            return Result.fail("Another visual edit is in progress.")
        try:
            if self.closed:
                return Result.fail("Studio has stopped.")
            verb = body.get("verb")
            if verb == "inspect":
                return Result(True, data=self.describe())
            if verb in ("start", "stop"):
                if self.draft:
                    raise ValueError("Approve or discard the draft first.")
                if verb == "start":
                    self.watcher.start()
                else:
                    self.watcher.stop()
                return Result(True, data=self.describe())
            if body.get("source", "main") != "main":
                raise ValueError("Worker previews are read-only. Choose Main project to edit.")
            if verb == "draft":
                return self.prepare(body)
            if verb == "undo" and not self.draft:
                undo = read_json(self.undo_path, {}) or {}
                if (
                    not undo
                    or undo.get("id") != body.get("id")
                    or undo["base"] != gitops.head(self.home)
                ):
                    raise ValueError("This undo is out of date.")
                publish(self.home, undo["file"], undo["expected"], undo["before"])
                self.undo_path.unlink()
                return Result(True, data=self.describe())
            draft = self.draft
            if not draft or body.get("id") != draft.ident:
                raise ValueError("That draft is no longer current.")
            if verb == "discard":
                self.discard()
                return Result(True, data=self.describe())
            if verb == "approve":
                if not draft.passed:
                    raise ValueError("The project checks must pass before approval.")
                self.verify(draft)
                backup = dict(
                    id=secrets.token_hex(16),
                    file=draft.file,
                    base=draft.base,
                    expected=digest(draft.after),
                    before=draft.before,
                )
                previous = read_json(self.undo_path, None)
                write_json_atomic(self.undo_path, backup, mode=0o600)
                try:
                    publish(self.home, draft.file, digest(draft.before), draft.after)
                except (OSError, ValueError):
                    if previous:
                        write_json_atomic(self.undo_path, previous, mode=0o600)
                    else:
                        self.undo_path.unlink(missing_ok=True)
                    raise
                self.discard()
                return Result(True, data=self.describe())
            raise ValueError("Unknown edit action.")
        except (ValueError, OSError, gitops.GitError) as exc:
            return Result.fail(str(exc), 2)
        finally:
            self.lock.release()

    def verify(self, draft: Draft) -> None:
        active = self.current().data
        if (
            draft.base != gitops.head(self.home)
            or draft.fingerprint != inputs(self.home)
            or read(self.home, draft.file) != draft.before
            or active["url"] != draft.url
            or active["revision"] != draft.revision
        ):
            raise ValueError(
                "The original changed. Discard the draft and select the element again."
            )

    def prepare(self, body: dict[str, Any]) -> Result:
        active = self.current().data
        previous = self.draft
        if previous:
            if body.get("id") != previous.ident:
                raise ValueError("A different draft is open. Finish it first.")
            self.verify(previous)
        elif body.get("id"):
            raise ValueError("The draft is no longer current.")
        if (
            not active["url"]
            or active["url"] != body.get("url")
            or active["revision"] != body.get("revision")
        ):
            raise ValueError("The preview changed. Select the element again.")
        target, request = body.get("selection"), body.get("request")
        if (
            not isinstance(request, str)
            or not request.strip()
            or len(request) > 3000
            or not isinstance(target, dict)
            or set(target) - {"position"} != {"tag", "text", "selector", "path"}
            or not all(isinstance(v, str) and len(v) <= 512 for v in target.values())
            or not re.fullmatch("[a-z][a-z0-9-]*", target["tag"])
            or not target["selector"]
        ):
            raise ValueError("Select an element and enter a short instruction.")
        if previous and previous.target != target:
            raise ValueError("Select the original element to refine this draft.")
        path = unquote(target["path"])
        if (
            not path.startswith("/")
            or path.startswith("//")
            or "\\" in path
            or ".." in path.split("/")
        ):
            raise ValueError("Invalid page.")
        vite = bool(self.watcher.current())
        if not vite and webdev.supported(self.home):
            raise ValueError("Start Vite and select the element there to edit source files.")
        if vite and path != "/":
            raise ValueError("Edit the Vite entry page first.")
        entry = (
            "index.html"
            if vite
            else active["root"] + path + ("index.html" if path.endswith("/") else "")
        )
        base = gitops.head(self.home)
        tmp = tempfile.TemporaryDirectory(prefix="forge-edit-")
        dest = Path(tmp.name) / "project"
        try:
            fingerprint = inputs(self.home)
            copy_project(self.home, dest)
            label = previous.label if previous else target["text"]
            if previous:
                safe_file(dest, previous.file).write_bytes(previous.after.encode())
            if body.get("engine") == "local":
                name = entry
                after, label = element_edits.local(
                    read(dest, name), dict(target, text=label), request.strip()
                )
            elif body.get("engine") == "design":
                from forge import design

                name = "src/style.css" if vite else active["root"] + "/style.css"
                after = design.stylesheet(read(dest, name), request.strip())
            elif body.get("engine") == "claude":
                files = candidates(dest, entry, vite, target)
                if previous:
                    files = {previous.file: read(dest, previous.file)}
                name, after = element_edits.apply_answer(
                    files, propose(self.cfg, target, request, files)
                )
            else:
                raise ValueError("Unknown edit mode.")
            if previous and name != previous.file:
                raise ValueError("Finish the current file before editing another one.")
            before = previous.before if previous else read(dest, name)
            if after == before or len(after.encode()) > LIMIT:
                raise ValueError("No usable change to preview.")
            safe_file(dest, name).write_bytes(after.encode())
            result = gate.run_gate(
                self.cfg.project.gate,
                dest,
                timeout=120,
                env=clean_env(add={"TMPDIR": tmp.name}),
                argv=webdev.isolated(["bash", "-c", self.cfg.project.gate], Path(tmp.name)),
            )
            root = dest / active["root"]
            if vite:
                root = Path(tmp.name) / "built"
                webdev.build_once(dest, root)
            if read(dest, name) != after:
                raise ValueError("The build rewrote the edited file. Edit its source instead.")
            draft = Draft(
                secrets.token_hex(16),
                name,
                before,
                after,
                target,
                label,
                fingerprint,
                base,
                active["url"],
                active["revision"],
                result.passed,
                tmp,
                root,
            )
            self.verify(draft)
            info = self.previews.publish(root)
            if not info.data.get("url"):
                raise ValueError("This draft has no previewable index.html.")
            diff = "".join(
                difflib.unified_diff(
                    before.splitlines(True), after.splitlines(True), fromfile=name, tofile=name
                )
            )
            self.discard()
            self.draft = draft
            self.watcher.reviewing = True
            self.previews.hold(draft.url, True)
            self.previews.hold(info.data["url"], True)
            self.pending = dict(
                selection=target,
                request=request,
                original=active,
                id=draft.ident,
                file=name,
                passed=result.passed,
                checks=result.summary()
                if result.passed
                else result.summary() + "\n" + result.tail[-800:],
                diff=diff,
                url=info.data["url"],
            )
            return Result(True, data=self.pending)
        finally:
            if not self.draft or self.draft.temp is not tmp:
                tmp.cleanup()
