"""The adapter interface every engine implements."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from forge.config import Config, Route
from forge.events import Event, Totals


@dataclass
class SessionSpec:
    """Everything an engine needs to start one session."""

    session_id: str
    role: str
    bead: str
    prompt: str
    route: Route
    cwd: Path
    cfg: Config
    work_dir: Path  # a private folder for this session's settings and output files
    max_turns: int = 0  # 0: no limit
    max_usd: float = 0.0  # 0: no limit
    schema: dict[str, Any] | None = None  # ask for structured output of this shape
    write_roots: list[Path] = field(default_factory=list)  # writable besides cwd
    review_base: str = ""  # for engines with a built-in review command
    skills: bool = False  # the session must be able to run a skill (/simplify)
    resume: str = ""  # continue this earlier session of the engine (the planning chat)


@dataclass
class Launch:
    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)  # added to the scrubbed environment
    output_file: Path | None = None  # where the engine writes its last message, if it does


class Engine(Protocol):
    name: str

    def launch(self, spec: SessionSpec) -> Launch:
        """The command line and environment for a session."""
        ...

    def parse(self, obj: dict[str, Any]) -> list[Event]:
        """One line of the engine's JSON stream as common events."""
        ...

    def structured(self, totals: Totals, launch: Launch) -> Any:
        """The session's structured output, or None."""
        ...

    def cost(self, totals: Totals, route: Route, cfg: Config) -> tuple[float | None, str]:
        """(dollars or None, how the figure was obtained)."""
        ...

    def preflight(self, cfg: Config, route: Route) -> str:
        """A check before the first session on a route: "" or what is wrong."""
        ...


def extract_json(text: str) -> Any:
    """The JSON value in ``text``: the whole text, or the last fenced block,
    or the last top-level object. None when there is none."""
    import json
    import re

    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for block in reversed(re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL)):
        try:
            return json.loads(block)
        except json.JSONDecodeError:
            continue
    decoder = json.JSONDecoder()
    best = None
    for match in re.finditer(r"\{", text):
        try:
            value, end = decoder.raw_decode(text[match.start() :])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and (best is None or len(str(value)) > len(str(best))):
            best = value
    return best
