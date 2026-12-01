"""The common events every engine's stream is parsed into, and their totals."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RateInfo:
    """A provider saying how full a usage window is, or that it is full."""

    rejected: bool = False
    resets_at: float | None = None  # epoch seconds
    window: str = ""  # "five_hour", "seven_day", ...
    five_hour: float | None = None  # utilization 0..1
    seven_day: float | None = None
    five_hour_resets_at: float | None = None
    seven_day_resets_at: float | None = None
    message: str = ""


@dataclass(frozen=True)
class Event:
    """One thing that happened in a session.

    kind: ``init``, ``tool``, ``tool_failed``, ``text``, ``thinking``, ``turn``,
    ``usage``, ``rate``, ``result`` or ``error``.
    """

    kind: str
    tool: str = ""
    detail: str = ""  # the command, the file, or the message text
    model: str = ""
    cwd: str = ""
    external_id: str = ""  # the engine's own session or thread id
    # usage (per turn, or final when ``final`` is set)
    output_tokens: int = 0
    thinking_tokens: int = 0
    input_tokens: int = 0  # prompt size of the turn, cache included: a level
    cached_tokens: int = 0
    # What was sent over the whole session (result) or one whole turn (usage):
    # keys "input" (not cached), "cache_write" and "cache_read".
    sent: dict[str, int] = field(default_factory=dict)
    final: bool = False
    rate: RateInfo | None = None
    # result
    is_error: bool = False
    subtype: str = ""
    cost_usd: float | None = None
    turns: int | None = None
    structured: Any = None
    model_usage: dict[str, dict[str, int]] = field(default_factory=dict)
    api_status: int | None = None
    terminal: str = ""  # why the engine says the session ended ("api_error", ...)


@dataclass
class Totals:
    """A session's running totals, folded from its events."""

    model: str = ""
    cwd: str = ""
    external_id: str = ""
    turns: int = 0
    tools: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    context_tokens: int = 0  # the largest prompt seen
    cached_tokens: int = 0
    first_prompt_tokens: int = 0  # the first request: the fixed prompt plus the brief
    sent: dict[str, int] = field(default_factory=dict)  # input, cache_write, cache_read
    cost_usd: float | None = None  # as reported by the engine
    model_usage: dict[str, dict[str, int]] = field(default_factory=dict)
    finished: bool = False  # a result event arrived
    is_error: bool = False
    subtype: str = ""
    api_status: int | None = None
    terminal: str = ""
    result_text: str = ""
    last_text: str = ""  # the last thing the agent said
    structured: Any = None
    rate: RateInfo | None = None  # the newest rate information seen
    errors: list[str] = field(default_factory=list)

    def add(self, event: Event) -> None:
        kind = event.kind
        if kind == "init":
            self.model = event.model or self.model
            self.cwd = event.cwd or self.cwd
            self.external_id = event.external_id or self.external_id
        elif kind == "tool":
            self.tools += 1
        elif kind == "text":
            if event.detail.strip():
                self.last_text = event.detail
        elif kind == "turn":
            self.turns += 1
        elif kind == "usage":
            if event.final:
                self.output_tokens = event.output_tokens or self.output_tokens
                self.thinking_tokens = event.thinking_tokens or self.thinking_tokens
            else:
                self.output_tokens += event.output_tokens
                self.thinking_tokens += event.thinking_tokens
            self.context_tokens = max(self.context_tokens, event.input_tokens)
            if event.input_tokens and not self.first_prompt_tokens:
                self.first_prompt_tokens = event.input_tokens
            if event.cached_tokens:
                self.cached_tokens = event.cached_tokens
            for key, value in event.sent.items():
                self.sent[key] = self.sent.get(key, 0) + value
        elif kind == "rate":
            if event.rate is not None:
                self.rate = _merge_rate(self.rate, event.rate)
        elif kind == "error":
            self.errors.append(event.detail)
            if event.rate is not None:
                self.rate = _merge_rate(self.rate, event.rate)
        elif kind == "result":
            self.finished = True
            self.is_error = event.is_error
            self.subtype = event.subtype
            self.api_status = event.api_status
            self.terminal = event.terminal
            self.result_text = event.detail or self.result_text
            if event.cost_usd is not None:
                self.cost_usd = event.cost_usd
            if event.turns and (not self.turns or event.turns > self.turns):
                self.turns = event.turns
            if event.structured is not None:
                self.structured = event.structured
            if event.sent:
                self.sent = dict(event.sent)  # the engine's own total replaces the sum
            if event.model_usage:
                self.model_usage = event.model_usage
                output = sum(u.get("outputTokens", 0) for u in event.model_usage.values())
                if output:
                    self.output_tokens = output


def _merge_rate(old: RateInfo | None, new: RateInfo) -> RateInfo:
    """Fold newer rate information into what is known.

    A rejection, once seen, stays, and its first reset time is kept: the
    provider's own event gives the exact time, and an error message that
    follows it is less precise.
    """
    if old is None:
        return new
    keep_old = old.rejected
    return RateInfo(
        rejected=old.rejected or new.rejected,
        resets_at=(old.resets_at or new.resets_at)
        if keep_old
        else (new.resets_at or old.resets_at),
        window=(old.window or new.window) if keep_old else (new.window or old.window),
        five_hour=new.five_hour if new.five_hour is not None else old.five_hour,
        seven_day=new.seven_day if new.seven_day is not None else old.seven_day,
        five_hour_resets_at=new.five_hour_resets_at or old.five_hour_resets_at,
        seven_day_resets_at=new.seven_day_resets_at or old.seven_day_resets_at,
        message=(old.message or new.message) if keep_old else (new.message or old.message),
    )


def short(text: str, limit: int = 160) -> str:
    """One line, cut to ``limit`` characters."""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
