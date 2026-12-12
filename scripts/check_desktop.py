"""Exercise the native navigation delegate and a real sandboxed preview on macOS."""

import http.server
import json
import plistlib
import re
import signal
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path

from forge import preview

SWIFT = """
let app=NSApplication.shared
app.setActivationPolicy(.prohibited)
let controller=Forge()
let web=WKWebView(frame:NSRect(x:0,y:0,width:820,height:640))
controller.view=web
web.navigationDelegate=controller
let url=URL(string:CommandLine.arguments[1])!
controller.origin=url
web.load(URLRequest(url:url))
var count=0
Timer.scheduledTimer(withTimeInterval:0.25,repeats:true) { _ in
    count += 1
    web.evaluateJavaScript("document.title") { answer,error in
        if answer as? String=="rendered" { print("Native preview loaded");exit(0) }
        if count>32 { print("Native preview failed",answer ?? "?");exit(1) }
    }
}
app.run()
"""


def check() -> None:
    source = (
        Path(__file__)
        .with_name("Forge.swift")
        .read_text()
        .split("let app = NSApplication.shared")[0]
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        (path / "main.swift").write_text(source + SWIFT)
        subprocess.run(["swiftc", path / "main.swift", "-o", path / "check"], check=True)
        (path / "index.html").write_text('<script>parent.postMessage("rendered","*")</script>')
        site = preview.Previews()
        url = site.publish(path).data["url"]

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    (
                        "<title>waiting</title><script>window.onmessage=e=>document.title=e.data</script>"
                        + f'<iframe sandbox="allow-scripts" src="{url}"></iframe>'
                    ).encode()
                )

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        site.app_port = server.server_port
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            subprocess.run(
                [path / "check", f"http://127.0.0.1:{server.server_port}/"], timeout=20, check=True
            )
        finally:
            server.shutdown()
            server.server_close()
            site.close()


def check_package() -> None:
    app = Path(__file__).resolve().parents[1] / "dist/Forge.app"
    root = app / "Contents/Resources"
    info = plistlib.loads((root.parent / "Info.plist").read_bytes())
    assert (root / info["CFBundleIconFile"]).is_file()
    channel = json.loads((root / "channel.json").read_text())
    if channel["feed"]:
        raise ValueError("Run this offline check with a local-only build.")
    with tempfile.TemporaryDirectory(prefix="Forge test ") as tmp:
        home = Path(tmp)
        env = {"HOME": tmp, "PATH": "/usr/bin:/bin"}
        proc = subprocess.Popen(
            [root / "runtime/bin/python3", "-IB", root / "desktop_update.py"],
            cwd=home,
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout
            first = proc.stdout.readline()
            match = re.search(r"http://127.0.0.1:\d+/", first)
            assert match, first
            with urllib.request.urlopen(match[0], timeout=5) as response:
                assert b"Workspace mode" in response.read()
            base = home / "Library/Application Support/Forge/updates" / channel["id"]
            runtime = base / "runtimes" / str(channel["sequence"])
            subprocess.check_output([runtime / "bin/forge", "--help"], cwd=home, env=env)
            subprocess.check_output(
                [
                    runtime / "bin/python3",
                    "-Ic",
                    "from playwright.sync_api import sync_playwright; "
                    "p=sync_playwright().start(); print(p.chromium.name); p.stop()",
                ],
                cwd=home,
                env=env,
            )
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=10)
        subprocess.run(["codesign", "--verify", app], check=True)
        print("Packaged server, worker CLI, visual runtime and post-launch signature passed")


if __name__ == "__main__":
    check()
    check_package()
