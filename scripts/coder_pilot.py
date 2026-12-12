"""Measure Forge prompt bytes. Optional macOS replay with a scripted loopback provider."""

import argparse
import json
import shutil
import subprocess
import tempfile
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

from forge import brief, config
from forge.api import Project
from forge.testing import MemoryTracker


def measure(root):
    cfg = config.from_dict(
        {
            "project": {"name": "sample", "bead_prefix": "ex", "human": "owner"},
            "ship": {"mode": "local"},
        },
        root,
    )
    project = Project.for_config(cfg, tracker=MemoryTracker())
    totals = [0, 0]
    names = [
        "double",
        "square",
        "negate",
        "abs_value",
        "sign",
        "is_even",
        "increment",
        "decrement",
        "triple",
        "halve",
    ]
    for variant in range(3):
        for name in names:
            bead = project.tracker.create(
                f"Implement {name}",
                description=f"Add {name} in app.py. Supported: integers from -100 to 100.",
                acceptance=(
                    f"1. {name} must pass the supplied examples.\n2. Reject non-integer input."
                ),
            )
            if variant:
                project.store.set_bead_state(bead.id, tester_files={"test_app.py": "fixture"})
            for index in (0, 1):
                project.cfg = replace(cfg, routing=replace(cfg.routing, minimal_coder=bool(index)))
                ctx = brief.Context(role="coder", base="main", branch="feature", dirty=variant == 2)
                prompt = brief.build(project, bead, ctx)
                totals[index] += len(prompt.encode())
                if name == "double" and variant == 0 and index:
                    sample = prompt
    return {
        "cases": len(names) * 3,
        "standard_bytes": totals[0],
        "minimal_bytes": totals[1],
    }, sample


class Reply(BaseHTTPRequestHandler):
    """One fixed bash call and one final response. No user input enters the command."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        second = any(m["role"] == "tool" for m in req["messages"])
        command = (
            "printf '%s\\n' 'def double(n):' "
            "'    if type(n) is not int: raise TypeError' '    return n * 2' > app.py"
        )
        if second:
            message = {"role": "assistant", "content": "Replay complete"}
        else:
            message = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "fixture",
                        "type": "function",
                        "function": {"name": "bash", "arguments": json.dumps({"command": command})},
                    }
                ],
            }
        reason = "stop" if second else "tool_calls"
        event = {
            "id": "pilot",
            "model": "pilot",
            "created": 1,
            "choices": [{"index": 0, "message": message, "finish_reason": reason}],
        }
        if req.get("stream"):
            event["object"] = "chat.completion.chunk"
            chunks = [
                dict(event, choices=[{"index": 0, "delta": delta, "finish_reason": end}])
                for delta, end in [(message, None), ({}, reason)]
            ]
            body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        else:
            body = json.dumps(event)
        self.send_response(200)
        self.send_header(
            "Content-Type", "text/event-stream" if req.get("stream") else "application/json"
        )
        self.end_headers()
        self.wfile.write(body.encode())


def replay(root, prompt):
    cli = shutil.which("freehand")
    if not cli or not shutil.which("sandbox-exec"):
        raise SystemExit("Replay requires macOS sandbox-exec and freehand on PATH.")
    work = root / "case"
    work.mkdir()
    with HTTPServer(("127.0.0.1", 0), Reply) as server:
        port = server.server_port
        policy = f"""(version 1)(allow default)(deny network*)
        (allow network-outbound (remote ip "localhost:{port}"))
        (deny file-write*)
        (allow file-write* (subpath {json.dumps(str(root))})(literal "/dev/null"))"""
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            result = subprocess.run(
                [
                    "/usr/bin/sandbox-exec",
                    "-p",
                    policy,
                    cli,
                    "-p",
                    "-",
                    "--json",
                    "--provider",
                    "openai-chat",
                    "--model",
                    "pilot",
                    "--api-base",
                    f"http://127.0.0.1:{port}/v1",
                    "--api-key-env",
                    "PILOT_KEY",
                ],
                env={
                    "PATH": "/usr/bin:/bin",
                    "HOME": str(root),
                    "TMPDIR": str(root),
                    "PILOT_KEY": "offline",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
                cwd=work,
                input=prompt,
                text=True,
                capture_output=True,
                timeout=35,
            )
        finally:
            server.shutdown()
    if result.returncode:
        raise SystemExit((result.stderr + result.stdout)[-1200:])
    events = [json.loads(line) for line in result.stdout.splitlines()]
    types = [event["type"] for event in events]
    if not {"tool_start", "tool_end", "result"}.issubset(types) or not (work / "app.py").exists():
        raise SystemExit(f"Replay incomplete: {types}")
    return {"events": types, "provider": "scripted", "status": events[-1].get("status")}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", action="store_true")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        data, prompt = measure(root)
        data["replay"] = replay(root, prompt) if parser.parse_args().replay else None
        print(json.dumps(data))
