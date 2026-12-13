"""On-demand, read-only previews of static builds on separate loopback origins."""

from __future__ import annotations

import contextlib
import http.server
import mimetypes
import os
import secrets
import stat
import threading
import time
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from typing import BinaryIO
from urllib.parse import unquote, urlsplit

from forge import gitops
from forge.api import Result
from forge.config import Config

# Never serve the checkout itself, even if it contains index.html.
ROOTS = ("dist", "build", "out", "site", "public")
ASSETS = frozenset(
    [
        "html",
        "htm",
        "js",
        "mjs",
        "css",
        "json",
        "webmanifest",
        "wasm",
        "png",
        "gif",
        "jpg",
        "jpeg",
        "webp",
        "avif",
        "ico",
        "svg",
        "woff",
        "woff2",
        "ttf",
        "otf",
        "mp3",
        "wav",
        "ogg",
        "mp4",
        "webm",
        "vtt",
    ]
)
MAX_BYTES = 32 * 1024 * 1024
LEASE = 60  # seconds after the workspace stops polling
Stamp = tuple[int, int, int, int]

# Key presses in the sandbox do not bubble to the workspace. Forward only an
# unhandled Escape on frame navigations, without changing the build on disk.
ESCAPE = b"""<script>
window.addEventListener("keydown", event => {
  if (event.key === "Escape" && !event.defaultPrevented)
    parent.postMessage("forge:exit-expanded-preview", "*");
});
</script>"""


@contextlib.contextmanager
def _file(root: Path, name: str) -> Iterator[BinaryIO]:
    """Open each component relative to its parent, without following links."""
    parts = name.split("/")
    if (
        len(parts) > 32
        or any(not part or part.startswith(".") or part == "node_modules" for part in parts)
        or "\\" in name
        or not name.isprintable()
        or Path(name).suffix[1:].lower() not in ASSETS
    ):
        raise ValueError("Not a web asset")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    with contextlib.ExitStack() as stack:
        directory = os.open(root.parent, flags)
        stack.callback(os.close, directory)
        for part in [root.name, *parts[:-1]]:
            directory = os.open(part, flags, dir_fd=directory)
            stack.callback(os.close, directory)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
            raise ValueError("Not a standalone web asset")
        with os.fdopen(fd, "rb", closefd=False) as file:
            yield file


def _stamp(file: BinaryIO) -> Stamp:
    info = os.fstat(file.fileno())
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _version(root: Path, name: str) -> Stamp | None:
    try:
        with _file(root, name) as file:
            return _stamp(file)
    except (OSError, ValueError):
        return None


class Site:
    """Watch just the entry page and assets requested by this preview."""

    def __init__(self, root: Path, port: int) -> None:
        self.root = root
        self.host = f"{secrets.token_hex(16)}.localhost:{port}"
        self.expires = time.monotonic() + LEASE
        self.revision = 1
        self.lock = threading.Lock()
        self.watched: dict[str, Stamp | None] = {"index.html": _version(root, "index.html")}

    def poll(self) -> int:
        with self.lock:
            if any(_version(self.root, path) != old for path, old in self.watched.items()):
                self.revision += 1
                self.watched = {"index.html": _version(self.root, "index.html")}
            return self.revision

    def read(self, name: str) -> bytes | None:
        stamp = None
        data = None
        try:
            with _file(self.root, name) as file:
                stamp = _stamp(file)
                data = file.read(MAX_BYTES + 1)
        except (OSError, ValueError):
            pass
        with self.lock:
            if len(self.watched) < 2048:
                self.watched.setdefault(name, stamp)
        return data if data is not None and len(data) <= MAX_BYTES else None


class AssetHandler(http.server.BaseHTTPRequestHandler):
    previews: Previews

    def do_GET(self) -> None:  # noqa: N802
        site = self.previews.lookup(self.headers.get("Host", ""))
        if site is None or self.path.startswith("//"):
            self.send_error(404)
            return
        name = unquote(urlsplit(self.path).path).removeprefix("/")
        if not name or name.endswith("/"):
            name += "index.html"
        data = site.read(name)
        origin = "http://" + site.host
        code = 200
        if data is None:
            code = 404
            mime = "text/html"
            data = (
                b"<!doctype html><title>Page unavailable</title>"
                b"<h1>Page unavailable</h1><p>This file is missing or cannot be previewed.</p>"
                b'<a href="/">Back to the start page</a>'
            )
        else:
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if mime == "text/html":
            mime += "; charset=utf-8"
            if self.headers.get("Sec-Fetch-Dest") == "iframe":
                picker = resources.files("forge.data").joinpath("select.js").read_bytes()
                data += ESCAPE + b"<script>" + picker + b"</script>"
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        # Sandboxed module imports and fetches have an opaque origin.
        self.send_header("Access-Control-Allow-Origin", "null")
        self.send_header(
            "Content-Security-Policy",
            f"sandbox allow-scripts; default-src 'none'; base-uri 'none'; form-action 'none'; "
            f"script-src {origin} 'unsafe-inline'; style-src {origin} 'unsafe-inline'; "
            f"img-src {origin} data: blob:; font-src {origin} data:; media-src {origin} blob:; "
            f"connect-src {origin}; frame-ancestors http://127.0.0.1:{self.previews.app_port} "
            f"http://localhost:{self.previews.app_port}",
        )
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        pass


class Previews:
    """One lazy listener. Each build gets an independent, short-lived hostname."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.server: http.server.ThreadingHTTPServer | None = None
        self.sites: dict[str, Site] = {}
        self.app_port = 0
        self.closed = False

    def lookup(self, host: str) -> Site | None:
        with self.lock:
            site = self.sites.get(host)
            return site if site and site.expires > time.monotonic() else None

    def status(self, cfg: Config, source: object) -> Result:
        folders = {"main": cfg.primary}
        for i, folder in enumerate(cfg.coder_worktrees(expanded=True), 1):
            folders[f"coder-{i}"] = folder
        if not isinstance(source, str) or source not in folders:
            return Result.fail("Unknown preview source.", 2)
        base = folders[source]
        if (
            source != "main"
            and base not in cfg.coder_worktrees()
            and not gitops.owns_worker(cfg.primary, base)
        ):
            return Result.fail("No active worker checkout for this preview.", 2)
        root = next((base / r for r in ROOTS if _version(base / r, "index.html")), None)
        return self.publish(root)

    def hold(self, url: str, active: bool) -> None:
        """Keep an in-progress comparison reachable across tab switches."""
        with self.lock:
            site = self.sites.get(urlsplit(url).netloc)
            if site:
                site.expires = float("inf") if active else time.monotonic() + LEASE

    def retire(self, root: Path) -> None:
        with self.lock:
            self.sites = {key: s for key, s in self.sites.items() if s.root != root}

    def publish(self, root: Path | None) -> Result:
        if root is None or not _version(root, "index.html"):
            return Result(True, data={"url": "", "root": "", "revision": 0})
        with self.lock:
            if self.closed:
                return Result.fail("Preview service has stopped.", 2)
            if self.server is None:
                handler = type("PreviewHandler", (AssetHandler,), {"previews": self})
                self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
                threading.Thread(target=self.server.serve_forever, daemon=True).start()
            now = time.monotonic()
            self.sites = {k: s for k, s in self.sites.items() if s.expires > now}
            site = next((s for s in self.sites.values() if s.root == root), None)
            if not site:
                site = Site(root, self.server.server_port)
                self.sites[site.host] = site
            site.expires = max(site.expires, now + LEASE)
        return Result(
            True, data={"url": f"http://{site.host}/", "root": root.name, "revision": site.poll()}
        )

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self.sites.clear()
            server, self.server = self.server, None
        if server:
            server.shutdown()
            server.server_close()
