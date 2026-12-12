"""Managed Vite development builds served by Forge's existing preview listener."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from forge.env import clean_env
from forge.gate import run_gate
from forge.runner import stop_group

IDLE = 90
VITE = Path("node_modules/vite/bin/vite.js")


def supported(base: Path) -> bool:
    return (
        (base / VITE).is_file() and (base / "index.html").is_file() and bool(shutil.which("node"))
    )


def command(base: Path, output: Path) -> list[str]:
    return [
        "node",
        str(base / VITE),
        "build",
        "--mode",
        "development",
        "--outDir",
        str(output),
        "--emptyOutDir",
        "--minify",
        "false",
    ]


def isolated(argv: list[str], folder: Path) -> list[str]:
    """Constrain draft checks to temporary writes and offline operation on macOS."""
    if not Path("/usr/bin/sandbox-exec").is_file():
        return argv
    allowed = json.dumps(str(folder.resolve()))
    profile = (
        "(version 1)(allow default)(deny network*)(deny file-write*)"
        f'(allow file-write* (subpath {allowed}) (literal "/dev/null"))'
    )
    return ["/usr/bin/sandbox-exec", "-p", profile, *argv]


def build_once(base: Path, output: Path) -> None:
    result = run_gate(
        "Vite draft build",
        base,
        timeout=90,
        env=clean_env(add={"TMPDIR": str(base.parent)}),
        argv=isolated(command(base, output), base.parent),
    )
    if not result.passed or not (output / "index.html").is_file():
        raise ValueError("Draft build failed. " + result.tail[-800:])


class Watcher:
    """One managed process group per project. No project-supplied shell command."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.lock = threading.RLock()
        self.proc: subprocess.Popen[bytes] | None = None
        self.directory: tempfile.TemporaryDirectory[str] | None = None
        self.deadline = 0.0
        self.paused = self.reviewing = False
        self.problem = ""

    def start(self) -> None:
        with self.lock:
            self.paused = False
            if self.current():
                return
            if not supported(self.home):
                raise ValueError("Install Vite locally in a project with an index.html first.")
            self.problem = ""
            self.directory = tempfile.TemporaryDirectory(prefix="forge-vite-")
            temp = Path(self.directory.name)
            try:
                with (temp / "output.log").open("wb") as log:
                    self.proc = subprocess.Popen(
                        [*command(self.home, temp / "dist"), "--watch"],
                        cwd=self.home,
                        env=clean_env(),
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
            except OSError:
                self.stop()
                raise
            self.deadline = time.monotonic() + IDLE
            threading.Thread(target=self._watch, args=(self.proc,), daemon=True).start()

    def _watch(self, proc: subprocess.Popen[bytes]) -> None:
        while True:
            time.sleep(1)
            with self.lock:
                if self.proc is not proc:
                    return
                if proc.poll() is not None:
                    self.stop()
                    return
                if not self.reviewing and time.monotonic() >= self.deadline:
                    self.stop()
                    self.paused = True
                    return

    def current(self) -> Path | None:
        with self.lock:
            if self.paused:
                self.start()
            if self.proc and self.proc.poll() is not None:
                self.stop()
            if not self.directory:
                return None
            self.deadline = time.monotonic() + IDLE
            return Path(self.directory.name) / "dist"

    def stop(self) -> None:
        with self.lock:
            self.paused = False
            if self.proc:
                if self.proc.poll() is not None and self.directory:
                    self.problem = "Vite stopped."
                    with (
                        contextlib.suppress(OSError),
                        (Path(self.directory.name) / "output.log").open("rb") as log,
                    ):
                        log.seek(max(0, os.fstat(log.fileno()).st_size - 500))
                        self.problem += " " + log.read().decode(errors="replace")
                stop_group(self.proc.pid, 1, proc=self.proc)
                self.proc.wait(timeout=5)
                self.proc = None
            if self.directory:
                self.directory.cleanup()
                self.directory = None
