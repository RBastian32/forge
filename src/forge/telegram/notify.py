"""Send short Telegram messages about the project, and record decision messages.

The bot token is part of every request URL, so nothing here prints or returns
a URL or a raw exception. ``Notifier`` never raises.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forge.config import Config

# Telegram accepts 4096 characters; the margin keeps clear of that limit.
MAX_LENGTH = 4000
TRIES = 3
RETRY_SECONDS = 5
RETRY_AFTER_MAX = 60
DECISION_TARGETS = ("escalated", "parked", "plan-review")
URL_RE = re.compile(r"https?://\S+")


def default_state_dir() -> Path:
    return Path.home() / ".local/state/forge-telegram"


def truncate(text: str, limit: int = MAX_LENGTH) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def stderr_log(text: str) -> None:
    print(f"{time.strftime('%H:%M:%S')}  telegram: {text}", file=sys.stderr, flush=True)


@dataclass
class Reply:
    ok: bool
    result: Any = None
    retry_after: int | None = None
    error: str = ""
    status: int | None = None


class Notifier:
    def __init__(
        self,
        cfg: Config,
        env: Mapping[str, str] | None = None,
        state_dir: Path | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        title: Callable[[str], str] | None = None,
        timeout: float = 20,
    ) -> None:
        self.cfg = cfg
        self.env = os.environ if env is None else env
        self.state_dir = state_dir or default_state_dir()
        self.sleep = sleep
        self.title = title
        self.timeout = timeout
        self.project: Any = None  # set by tests; otherwise opened from cfg when needed

    # ---- configuration ----
    @property
    def token(self) -> str:
        return self.env.get(self.cfg.telegram.token_env, "")

    @property
    def chat_id(self) -> str:
        return self.env.get(self.cfg.telegram.chat_id_env, "")

    @property
    def user_id(self) -> str:
        """The sender who may answer; the chat id when unset (a private chat)."""
        return self.env.get(self.cfg.telegram.user_id_env, "") or self.chat_id

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.telegram.enabled and self.token and self.chat_id)

    def problem(self) -> str:
        """Why Telegram is not usable, or an empty string."""
        t = self.cfg.telegram
        if not t.enabled:
            return "telegram.enabled is false in forge.toml"
        if not self.token:
            return f"{t.token_env} is not set"
        if not self.chat_id:
            return f"{t.chat_id_env} is not set"
        return ""

    @property
    def sent_path(self) -> Path:
        return self.state_dir / "sent.jsonl"

    def ensure_state_dir(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(OSError):
            self.state_dir.chmod(0o700)

    # ---- the Bot API ----
    def call(self, method: str, payload: dict[str, Any], *, timeout: float | None = None) -> Reply:
        """One Bot API call. The error text never holds the URL or the token."""
        request = urllib.request.Request(
            f"{self.cfg.telegram.api_url.rstrip('/')}/bot{self.token}/{method}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as err:
            status = err.code
            try:
                raw = err.read()
            except Exception:  # noqa: BLE001 - a body that breaks off is no body
                raw = b""
        except Exception as err:  # noqa: BLE001 - its text can hold the URL
            return Reply(False, error=f"{method} failed: network error ({type(err).__name__})")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if status == 200 and body.get("ok"):
            return Reply(True, result=body.get("result"), status=status)
        params = body.get("parameters")
        retry = params.get("retry_after") if isinstance(params, dict) else None
        return Reply(
            False,
            retry_after=retry if isinstance(retry, int) else None,
            error=(
                f"{method} failed: HTTP {status}, error_code {body.get('error_code', '-')}: "
                f"{self._scrub(str(body.get('description', 'no description')))}"
            ),
            status=status,
        )

    def _scrub(self, text: str) -> str:
        token = self.token
        return text.replace(token, "<token>") if token else text

    def check(self) -> tuple[bool, str]:
        problem = self.problem()
        if problem:
            return False, problem
        reply = self.call("getMe", {})
        if reply.ok and isinstance(reply.result, dict):
            return True, f"Telegram bot @{reply.result.get('username', '?')} is ready"
        return False, self._scrub(reply.error or "getMe failed")

    def send(
        self, text: str, *, sound: bool = False, bead: str = "", decision: bool = False
    ) -> bool:
        """Send one message. Never raises; False when disabled or every try failed."""
        try:
            return self._send(text, sound=sound, bead=bead, decision=decision)
        except Exception:  # noqa: BLE001 - a notification must never stop the dispatcher
            return False

    def send_reply(self, text: str, to_message_id: int) -> bool:
        """A silent answer to one message."""
        return (
            self._deliver(
                {
                    "text": truncate(text),
                    "disable_notification": True,
                    "reply_parameters": {"message_id": to_message_id},
                }
            )
            is not None
        )

    def _send(self, text: str, *, sound: bool, bead: str, decision: bool) -> bool:
        if not self.enabled:
            return False
        if sound and self._quiet():
            sound = False  # quiet hours: the message still arrives, silently
        message: dict[str, Any] = {"text": truncate(text)}
        if not sound:
            message["disable_notification"] = True
        if decision:
            message["reply_markup"] = {"force_reply": True, "input_field_placeholder": "Decision"}
        result = self._deliver(message)
        if result is None:
            return False
        if decision:
            self._record(result, bead, message["text"])
        return True

    def _quiet(self) -> bool:
        hours = self.cfg.quiet.hours
        if not hours:
            return False
        from forge import control

        return control.in_quiet_hours(hours)

    def _deliver(self, message: dict[str, Any]) -> dict[str, Any] | None:
        payload = {"chat_id": self.chat_id, **message}
        for attempt in range(1, TRIES + 1):
            reply = self.call("sendMessage", payload)
            if reply.ok:
                return reply.result if isinstance(reply.result, dict) else {}
            if attempt < TRIES:
                wait = RETRY_SECONDS
                if reply.retry_after is not None:
                    wait = min(max(reply.retry_after, 0), RETRY_AFTER_MAX)
                self.sleep(wait)
        return None

    def _record(self, result: dict[str, Any], bead: str, text: str) -> None:
        message_id = result.get("message_id")
        if not isinstance(message_id, int):
            return
        row = {
            "message_id": message_id,
            "bead": bead,
            "project": str(self.cfg.primary),
            "text": text,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        if self._pending_state:
            row["state"] = self._pending_state
        self.ensure_state_dir()
        fd = os.open(self.sent_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, (json.dumps(row) + "\n").encode())
        finally:
            os.close(fd)

    _pending_state = ""

    # ---- events -> messages ----
    def report(self, event: dict[str, Any], title: Callable[[str], str] | None = None) -> bool:
        """Send the message that one event of the event stream deserves, if any."""
        try:
            return self._report(event, title or self.title)
        except Exception:  # noqa: BLE001
            return False

    def _report(self, event: dict[str, Any], lookup: Callable[[str], str] | None) -> bool:
        kind = event.get("type")
        name = self.cfg.project.name
        bead = str(event.get("bead") or "")
        if kind == "notice":
            if not event.get("sound") or not event.get("text"):
                return False
            return self.send(f"{name}: {event['text']}", sound=True)
        if kind != "state_changed" or not bead:
            return False
        target = str(event.get("target") or "")
        reason = str(event.get("reason") or "").strip()
        label = bead
        if lookup is not None:
            try:
                found = lookup(bead)
            except Exception:  # noqa: BLE001
                found = ""
            if found:
                label = f"{bead} {found}"
        if target in ("escalated", "parked") and not event.get("passed"):
            from forge import lead

            if lead.is_on(self.cfg):
                # The lead looks first; the message is sent if it passes the stop on.
                return False
        if target in DECISION_TARGETS:
            return self._decision(name, bead, label, target, reason, by=str(event.get("by") or ""))
        if target == "blocked":
            return self.send(_join(f"{name}: {label} is blocked", reason), sound=True, bead=bead)
        if target == "merge":
            url = URL_RE.search(reason)
            head = f"{name}: {label} is ready to merge"
            detail = url.group(0) if url else reason
            return self.send(f"{head}\n{detail}" if detail else head)
        if target == "accept":
            tail = f" {reason}" if reason else ""
            return self.send(f"{name}: {label} was merged.{tail}")
        if not target:
            return False
        who = event.get("assignee")
        rnd = event.get("round")
        head = f"{name}: {label} is now {target}"
        if rnd:
            head += f" (round {rnd})"
        if who:
            head += f", with {who}"
        return self.send(head)

    def _answers(self, bead: str, target: str, reason: str, by: str) -> str:
        """The answers to pick from, as numbered lines ("" when there are none)."""
        try:
            from forge import questions
            from forge.api import Project

            project = self.project or Project.for_config(self.cfg)
            kind = "spec-question" if target == "escalated" else "parked"
            why = f"Parked by {'forge' if by == 'forge' else 'an agent'}: {reason}"
            found = questions.for_bead(project, project.tracker.show(bead), kind, why)
            return questions.numbered(found["options"], found["pick"], found["because"])
        except Exception:  # noqa: BLE001 - a message without the list is still a message
            return ""

    def _decision(
        self, name: str, bead: str, label: str, target: str, reason: str, *, by: str = ""
    ) -> bool:
        listed = "" if target == "plan-review" else self._answers(bead, target, reason, by)
        if listed:
            ask = (
                f"{listed}\n"
                "Reply to this message with the number of an answer, or with your own words."
            )
        elif target == "plan-review":
            ask = (
                f"Review the plan with: forge plan show {bead}\n"
                'Reply to this message with "approve" to approve it; '
                "anything else is sent back to the planner as what to change."
            )
        else:
            ask = (
                "Reply to this message to answer. "
                '"accept ..." accepts the work as it is; anything else is sent to the '
                "coder as the decision."
            )
        body = truncate(
            _join(f"{name}: {label} needs a decision ({target})", reason), MAX_LENGTH - len(ask) - 1
        )
        self._pending_state = target
        try:
            return self.send(f"{body}\n{ask}", sound=True, bead=bead, decision=True)
        finally:
            self._pending_state = ""


def _join(head: str, detail: str) -> str:
    return f"{head}\nReason: {detail}" if detail else head
