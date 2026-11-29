"""A fake Telegram Bot API on 127.0.0.1 for tests."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

TOKEN = "123456:SECRET-token"


class FakeTelegram:
    def __init__(self, token: str = TOKEN, chat_id: int = 42) -> None:
        self.token = token
        self.chat_id = chat_id
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.updates: list[dict[str, Any]] = []
        self.failures: list[tuple[int, dict[str, Any]]] = []
        self.next_message_id = 100
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                status, body = fake._answer(self.path, payload)
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> FakeTelegram:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # ---- what a test controls ----
    def queue_update(self, message: dict[str, Any]) -> int:
        with self._lock:
            uid = (self.updates[-1]["update_id"] + 1) if self.updates else 1
            self.updates.append({"update_id": uid, "message": message})
            return uid

    def fail_next(self, status: int, **parameters: Any) -> None:
        """The next call answers with STATUS; retry_after goes in the parameters."""
        body: dict[str, Any] = {"ok": False, "error_code": status, "description": "fake failure"}
        if parameters:
            body["parameters"] = parameters
        self.failures.append((status, body))

    def sent(self) -> list[dict[str, Any]]:
        return [p for m, p in self.requests if m == "sendMessage"]

    def calls(self, method: str) -> list[dict[str, Any]]:
        return [p for m, p in self.requests if m == method]

    # ---- the server ----
    def _answer(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        prefix = f"/bot{self.token}/"
        if not path.startswith(prefix):
            return 401, {"ok": False, "error_code": 401, "description": "Unauthorized"}
        method = path[len(prefix) :]
        with self._lock:
            self.requests.append((method, payload))
            if self.failures:
                return self.failures.pop(0)
            if method == "getMe":
                return 200, {"ok": True, "result": {"username": "forge_test_bot"}}
            if method == "sendMessage":
                self.next_message_id += 1
                return 200, {
                    "ok": True,
                    "result": {
                        "message_id": self.next_message_id,
                        "chat": {"id": self.chat_id},
                    },
                }
            if method == "getUpdates":
                offset = payload.get("offset", 0)
                return 200, {
                    "ok": True,
                    "result": [u for u in self.updates if u["update_id"] >= offset],
                }
        return 404, {"ok": False, "error_code": 404, "description": "unknown method"}


def incoming(
    text: str,
    *,
    reply_to: int | None,
    chat: int = 42,
    sender: int = 42,
    message_id: int = 7,
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "message_id": message_id,
        "chat": {"id": chat},
        "from": {"id": sender},
        "text": text,
    }
    if reply_to is not None:
        message["reply_to_message"] = {"message_id": reply_to}
    return message
