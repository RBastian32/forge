"""Read the human's Telegram replies to decision messages and apply them.

One reader serves every project that uses the same bot, because Telegram lets
only one ``getUpdates`` reader confirm updates: an exclusive lock on
``reply.lock`` keeps a second reader out. The offset is saved after each
update, atomically, so a restart neither loses nor repeats a decision.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, Any

from forge import actions
from forge.api import Project
from forge.config import Config
from forge.telegram.notify import RETRY_AFTER_MAX, Notifier, Reply, stderr_log

POLL_TIMEOUT = 30
HTTP_EXTRA = 10
RETRY_SECONDS = 5
ASK = "Reply to a decision message to answer a bead."


APPROVALS = frozenset({"approve", "approved", "ok", "okay", "yes", "lgtm", "go ahead"})


class Replies:
    def __init__(
        self,
        project: Project,
        notifier_or_cfg: Notifier | Config,
        env: Mapping[str, str] | None = None,
        state_dir: Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] = stderr_log,
    ) -> None:
        self.project = project
        if isinstance(notifier_or_cfg, Notifier):
            self.notifier = notifier_or_cfg
        else:
            self.notifier = Notifier(notifier_or_cfg, env=env, state_dir=state_dir)
        self.sleep = sleep
        self.log = log
        self.conflicts = 0
        self.last_wait = 0.0
        self._lock: IO[str] | None = None

    @property
    def state_dir(self) -> Path:
        return self.notifier.state_dir

    @property
    def offset_path(self) -> Path:
        return self.state_dir / "offset"

    # ---- the lock and the offset ----
    def take_lock(self) -> bool:
        self.notifier.ensure_state_dir()
        lock = open(self.state_dir / "reply.lock", "w")  # noqa: SIM115 - held for the reader's life
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return False
        self._lock = lock
        return True

    def release_lock(self) -> None:
        if self._lock is not None:
            self._lock.close()
            self._lock = None

    def read_offset(self) -> int | None:
        try:
            return int(self.offset_path.read_text().strip())
        except (OSError, ValueError):
            return None

    def save_offset(self, offset: int) -> None:
        self.notifier.ensure_state_dir()
        tmp = self.offset_path.with_name("offset.tmp")
        try:
            tmp.write_text(f"{offset}\n")
            os.replace(tmp, self.offset_path)
        except OSError as err:
            self.log(f"could not save the offset: {err.strerror}")

    # ---- polling ----
    def poll_once(self, timeout: int = POLL_TIMEOUT) -> int:
        """One long poll. The number of decisions applied. ``last_wait`` holds
        the seconds to wait before the next poll after a failure."""
        request: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message"]}
        offset = self.read_offset()
        if offset is not None:
            request["offset"] = offset
        reply = self.notifier.call("getUpdates", request, timeout=timeout + HTTP_EXTRA)
        if not reply.ok:
            self.last_wait = self._wait_after(reply)
            return 0
        self.conflicts = 0
        self.last_wait = 0.0
        applied = 0
        for update in reply.result if isinstance(reply.result, list) else []:
            uid = update.get("update_id") if isinstance(update, dict) else None
            if not isinstance(uid, int):
                continue
            message = update.get("message")
            try:
                applied += self.handle(message)
            except Exception as err:  # noqa: BLE001 - one bad update must not stop the reader
                self.log(f"update {uid} failed: {type(err).__name__}")
                # The reply was not applied. Say so, or the person believes
                # their decision went through.
                mid = message.get("message_id") if isinstance(message, dict) else None
                if isinstance(mid, int):
                    self.notifier.send_reply(
                        f"forge could not apply this reply ({type(err).__name__}). Nothing "
                        "changed. Please send it again, or use forge decide in a terminal.",
                        mid,
                    )
            self.save_offset(uid + 1)
        return applied

    def _wait_after(self, reply: Reply) -> float:
        wait = float(RETRY_SECONDS)
        if reply.status == 409:
            self.conflicts += 1
            if self.conflicts == 1:
                self.log("another reader or a webhook takes the updates; backing off")
            wait = float(min(RETRY_SECONDS * 2 ** (self.conflicts - 1), RETRY_AFTER_MAX))
        else:
            self.log(reply.error)
        if reply.retry_after is not None:
            wait = float(min(max(reply.retry_after, 0), RETRY_AFTER_MAX))
        return wait

    def run(self, stop: threading.Event) -> bool:
        """Poll until STOP is set. False when another reader holds the lock."""
        if not self.notifier.enabled:
            self.log(f"replies are off: {self.notifier.problem()}")
            return False
        if not self.take_lock():
            self.log("a reader already runs for this bot; not starting another")
            return False
        try:
            while not stop.is_set():
                self.poll_once()
                if self.last_wait and not stop.is_set():
                    if self.sleep is time.sleep:
                        stop.wait(self.last_wait)
                    else:
                        self.sleep(self.last_wait)
        finally:
            self.release_lock()
        return True

    # ---- one message ----
    def find_record(self, message_id: object) -> dict[str, Any] | None:
        """The newest sent.jsonl line for MESSAGE_ID that belongs to this project."""
        found = None
        try:
            lines = self.notifier.sent_path.read_text().splitlines()
        except OSError:
            return None
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (
                isinstance(row, dict)
                and row.get("message_id") == message_id
                and row.get("project") == str(self.project.cfg.primary)
            ):
                found = row
        return found

    def handle(self, message: object) -> int:
        """Apply one message. 1 when it was a decision that went through."""
        if not isinstance(message, dict):
            return 0
        chat = (message.get("chat") or {}).get("id")
        sender = (message.get("from") or {}).get("id")
        n = self.notifier
        if str(chat) != n.chat_id or str(sender) != n.user_id:
            self.log("ignored a message from another chat or sender")
            return 0
        original = message.get("reply_to_message")
        if not isinstance(original, dict):
            words = message.get("text")
            if isinstance(words, str) and words.strip().lower() in ("inbox", "/inbox"):
                from forge import inbox

                n.send(inbox.inbox(self.project).message)
            return 0
        record = self.find_record(original.get("message_id"))
        text = message.get("text")
        if record is None or not isinstance(text, str) or not text.strip():
            return 0
        bead = str(record.get("bead") or "")
        mid = message.get("message_id")
        if not bead:
            return 0
        if record.get("state") == "plan-review":
            result = self._plan(bead, text)
        else:
            result = self._decide(bead, text)
        if isinstance(mid, int):
            n.send_reply(result.message or f"{bead}: done", mid)
        return 1 if result.ok else 0

    def _decide(self, bead: str, text: str) -> Any:
        if re.fullmatch(r"\s*[1-9]\s*\.?\s*", text):
            # The number of one of the answers the message listed.
            from forge import questions

            return questions.answer(
                self.project, bead, int(text.strip().rstrip(".")), via="Telegram"
            )
        agents = self.project.cfg.agents
        outcome: str | None = None
        for name, value in ((agents.reviewer, "review"), (agents.coder, "fix")):
            match = re.match(rf"\s*{re.escape(name)}\b\s*[:,]?\s*", text, re.IGNORECASE)
            if match:
                text, outcome = text[match.end() :], value
                break
        return actions.decide(self.project, bead, text, outcome=outcome, via="Telegram")

    def _plan(self, bead: str, text: str) -> Any:
        from forge import planner

        # Only a bare "approve" approves. "Approve, but split the parser" asks
        # for a change, so it goes back to the planner with those words.
        if re.sub(r"[\W_]+", " ", text).strip().lower() in APPROVALS:
            return planner.approve(self.project, bead)
        return planner.reject(self.project, bead, text)
