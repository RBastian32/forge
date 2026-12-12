"""Engine adapters: Claude Code (cloud and local), Codex and agy."""

from __future__ import annotations

from forge.engines.agy import AgyEngine
from forge.engines.base import Engine, Launch, SessionSpec
from forge.engines.claude import ClaudeEngine, FwEngine
from forge.engines.codex import CodexEngine
from forge.events import Event, RateInfo, Totals

__all__ = ["Engine", "Event", "Launch", "RateInfo", "SessionSpec", "Totals", "get", "sniff"]


def get(name: str) -> Engine:
    if name in ("claude", "claude-local"):
        return ClaudeEngine(name)
    if name == "freehand":
        from forge.engines.freehand import FreeHandEngine

        return FreeHandEngine()
    if name == "fw":
        return FwEngine()
    if name == "codex":
        return CodexEngine()
    if name == "agy":
        return AgyEngine()
    raise ValueError(f"unknown engine {name!r}")


def sniff(obj: dict[str, object]) -> str:
    """Which engine wrote this line, for logs that have no forge header."""
    if "event" in obj:
        return "agy"
    kind = str(obj.get("type") or "")
    if kind.startswith(("turn.", "item.", "thread.")):
        return "codex"
    return "claude"
