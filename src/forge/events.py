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
    cost_usd: float | None = None  # as reported by the engine
    model_usage: dict[str, dict[str, int]] = field(default_factory=dict)
    finished: bool = False  # a result event arrived
    is_error: bool = False
    subtype: str = ""
    api_status: int | None = None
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
            if event.cached_tokens:
                self.cached_tokens = event.cached_tokens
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
            self.result_text = event.detail or self.result_text
            if event.cost_usd is not None:
                self.cost_usd = event.cost_usd
            if event.turns and (not self.turns or event.turns > self.turns):
                self.turns = event.turns
            if event.structured is not None:
                self.structured = event.structured
            if event.model_usage:
                self.model_usage = event.model_usage
                output = sum(u.get("outputTokens", 0) for u in event.model_usage.values())
                if output:
                    self.output_tokens = output


def _merge_rate(old: RateInfo | None, new: RateInfo) -> RateInfo:
    """Keep a rejection once seen; otherwise the newest information wins."""
    if old is None:
        return new
    if old.rejected and not new.rejected:
        return RateInfo(
            rejected=True,
            resets_at=old.resets_at,
            window=old.window,
            five_hour=new.five_hour if new.five_hour is not None else old.five_hour,
            seven_day=new.seven_day if new.seven_day is not None else old.seven_day,
            five_hour_resets_at=new.five_hour_resets_at or old.five_hour_resets_at,
            seven_day_resets_at=new.seven_day_resets_at or old.seven_day_resets_at,
            message=old.message,
        )
    return RateInfo(
        rejected=new.rejected,
        resets_at=new.resets_at or old.resets_at,
        window=new.window or old.window,
        five_hour=new.five_hour if new.five_hour is not None else old.five_hour,
        seven_day=new.seven_day if new.seven_day is not None else old.seven_day,
        five_hour_resets_at=new.five_hour_resets_at or old.five_hour_resets_at,
        seven_day_resets_at=new.seven_day_resets_at or old.seven_day_resets_at,
        message=new.message or old.message,
    )


def short(text: str, limit: int = 160) -> str:
    """One line, cut to ``limit`` characters."""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
