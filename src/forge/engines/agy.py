"""Antigravity CLI (``agy -p ... --output-format stream-json``)."""

from __future__ import annotations

import json
import re
from typing import Any

from forge.config import Config, Route
from forge.engines import pricing
from forge.engines.base import Launch, SessionSpec, extract_json
from forge.events import Event, Totals, short
from forge.ratelimit import rate_from_text

_EXIT = re.compile(r"exit(?:ed with)? code:?\s*(-?\d+)", re.IGNORECASE)


class AgyEngine:
    name = "agy"

    def __init__(self) -> None:
        self._text: dict[Any, str] = {}  # streamed reply text, by step index

    def launch(self, spec: SessionSpec) -> Launch:
        settings = spec.cfg.engines.get("agy")
        argv = [settings.bin or "agy", "-p", spec.prompt, "--dangerously-skip-permissions"]
        if spec.route.model:
            argv += ["--model", spec.route.model]
        if spec.route.effort:
            argv += ["--effort", spec.route.effort]
        argv += ["--output-format", "stream-json"]
        if spec.schema is not None:
            argv += ["--json-schema", json.dumps(spec.schema)]
        if settings.sandbox == "on":
            argv.append("--sandbox")
        return Launch(argv=argv)

    def parse(self, obj: dict[str, Any]) -> list[Event]:
        kind = obj.get("event") or obj.get("type")
        if kind == "init":
            init = obj.get("init") or {}
            return [
                Event(
                    "init",
                    cwd=str(init.get("cwd") or ""),
                    model=str(init.get("model") or ""),
                    external_id=str(
                        obj.get("conversation_id") or init.get("conversation_id") or ""
                    ),
                )
            ]
        if kind == "step_update":
            return self._step(obj.get("step_update") or {})
        if kind == "result":
            res = obj.get("result") or {}
            if not isinstance(res, dict):
                res = {"text": str(res)}
            usage = res.get("usage") or {}
            text = str(res.get("text") or res.get("response") or res.get("output") or "")
            error = res.get("error") or obj.get("error")
            status = str(res.get("status") or "")
            if not error and status and status.upper() not in ("SUCCESS", "OK", "DONE"):
                error = f"{status}: {text}" if text else status
            events: list[Event] = [
                Event(
                    "usage",
                    final=True,
                    output_tokens=int(usage.get("output_tokens") or 0),
                    thinking_tokens=int(usage.get("thinking_tokens") or 0),
                    cached_tokens=int(usage.get("cache_read_tokens") or 0),
                )
            ]
            if error:
                events.append(Event("error", detail=str(error), rate=rate_from_text(str(error))))
            events.append(
                Event(
                    "result",
                    detail=str(error) if error else text,
                    is_error=bool(error),
                    turns=res.get("num_turns") if isinstance(res.get("num_turns"), int) else None,
                    structured=res.get("structured_output"),
                )
            )
            return events
        if kind == "error":
            text = str(obj.get("message") or obj.get("error") or "error")
            return [Event("error", detail=text, rate=rate_from_text(text))]
        return []

    def _step(self, step: dict[str, Any]) -> list[Event]:
        step_type, state = step.get("step_type"), step.get("state")
        if step_type == "tool":
            info = step.get("tool_info") or {}
            params = info.get("parameters") or {}
            name = str(step.get("tool_name") or info.get("name") or "?")
            command = str(params.get("CommandLine") or "")
            detail = command or str(
                params.get("AbsolutePath") or params.get("TargetFile") or params.get("Query") or ""
            )
            if state == "ACTIVE":
                return [Event("tool", tool=name, detail=short(detail, 300))]
            if state == "DONE" and name == "run_command":
                match = _EXIT.search(str(info.get("output") or ""))
                if match and int(match.group(1)) != 0:
                    return [
                        Event(
                            "tool_failed",
                            tool=name,
                            detail=f"exit {match.group(1)}  {short(command, 200)}",
                        )
                    ]
            return []
        if step_type == "agent_response" and state == "ACTIVE":
            delta = step.get("text_delta")
            if isinstance(delta, str):
                key = step.get("step_index")
                self._text[key] = self._text.get(key, "") + delta
            return []
        if step_type == "agent_response" and state == "DONE":
            usage = step.get("usage") or {}
            cached = int(usage.get("cache_read_tokens") or 0)
            events = [
                Event("turn"),
                Event(
                    "usage",
                    output_tokens=int(usage.get("output_tokens") or 0),
                    thinking_tokens=int(usage.get("thinking_tokens") or 0),
                    input_tokens=int(usage.get("input_tokens") or 0) + cached,
                    cached_tokens=cached,
                ),
            ]
            text = self._text.pop(step.get("step_index"), "") or step.get("text")
            if isinstance(text, str) and text.strip():
                events.append(Event("text", detail=text))
            return events
        return []

    def preflight(self, cfg: Config, route: Route) -> str:
        return ""

    def structured(self, totals: Totals, launch: Launch) -> Any:
        if totals.structured is not None:
            return totals.structured
        return extract_json(totals.result_text or totals.last_text)

    def cost(self, totals: Totals, route: Route, cfg: Config) -> tuple[float | None, str]:
        if not route.model:
            return None, "unknown"
        cached = totals.cached_tokens
        estimated = pricing.estimate(
            route.model,
            inputs=max(totals.context_tokens - cached, 0),
            cached=cached,
            output=totals.output_tokens + totals.thinking_tokens,
            prices_path=cfg.paths.prices,
        )
        return estimated, "estimated" if estimated is not None else "unknown"
