"""Codex (``codex exec --json``), and its built-in review command."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path
from typing import Any

from forge import sandbox
from forge.config import Config, Route
from forge.engines import pricing
from forge.engines.base import Launch, SessionSpec, extract_json
from forge.events import Event, Totals, short
from forge.ratelimit import rate_from_text

# What a lean session leaves out of every request: the listings of bundled
# skills, apps and the multi-agent tools. With the user's config ignored (its
# plugins and MCP servers), a one-line request fell from 19,487 to 15,179 input
# tokens (measured 2026-11-29).
LEAN_OVERRIDES = (
    "skills.bundled.enabled=false",
    "skills.include_instructions=false",
    "features.multi_agent=false",
    "features.apps=false",
)


def user_default_model() -> str:
    """The model set in the user's Codex config ("" when none or unreadable).

    A lean session ignores that file, so "the Codex default" would otherwise
    stop meaning the model the user chose.
    """
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        data = tomllib.loads((home / "config.toml").read_text())
    except (OSError, ValueError):
        return ""
    model = data.get("model")
    return model if isinstance(model, str) else ""


class CodexEngine:
    name = "codex"

    def launch(self, spec: SessionSpec) -> Launch:
        cfg = spec.cfg
        settings = cfg.engines.get("codex")
        spec.work_dir.mkdir(parents=True, exist_ok=True)
        # A full review on Codex uses its review command, which reads the diff
        # against the base itself; the prompt becomes its instructions.
        review = spec.role == "reviewer" and spec.route.mode == "full" and bool(spec.review_base)
        argv = [settings.bin or "codex", "exec"]
        if review:
            argv += ["review", "--base", spec.review_base]
        argv += ["--json", "--skip-git-repo-check"]
        model = spec.route.model
        if settings.lean:
            argv += ["--ignore-user-config"]
            for override in LEAN_OVERRIDES:
                argv += ["-c", override]
            model = model or user_default_model()
        if model:
            argv += ["-m", model]
        if spec.route.effort:
            argv += ["-c", f"model_reasoning_effort={spec.route.effort}"]
        if settings.sandbox == "on" and not review:
            roots = [str(p) for p in sandbox.write_roots(cfg, spec.cwd)]
            argv += [
                "--sandbox",
                "workspace-write",
                "-c",
                f"sandbox_workspace_write.writable_roots={json.dumps(roots)}",
                "-c",
                "sandbox_workspace_write.network_access=true",
            ]
        elif settings.sandbox != "on":
            argv.append("--dangerously-bypass-approvals-and-sandbox")
        output = spec.work_dir / "last-message.txt"
        if spec.schema is not None:
            schema_path = spec.work_dir / "schema.json"
            schema_path.write_text(json.dumps(spec.schema))
            argv += ["--output-schema", str(schema_path)]
        argv += ["-o", str(output), spec.prompt]
        return Launch(argv=argv, output_file=output)

    def parse(self, obj: dict[str, Any]) -> list[Event]:
        kind = obj.get("type")
        if kind == "thread.started":
            return [Event("init", external_id=str(obj.get("thread_id") or ""))]
        if kind == "turn.started":
            return [Event("turn")]
        if kind == "turn.completed":
            usage = obj.get("usage") or {}
            cached = int(usage.get("cached_input_tokens") or 0)
            return [
                Event(
                    "usage",
                    output_tokens=int(usage.get("output_tokens") or 0),
                    thinking_tokens=int(usage.get("reasoning_output_tokens") or 0),
                    input_tokens=int(usage.get("input_tokens") or 0),
                    cached_tokens=cached,
                    # Codex reports a whole turn (several requests) at once.
                    sent={
                        "input": max(0, int(usage.get("input_tokens") or 0) - cached),
                        "cache_write": int(usage.get("cache_write_input_tokens") or 0),
                        "cache_read": cached,
                    },
                ),
                Event("result"),
            ]
        if kind in ("turn.failed", "error"):
            error = obj.get("error")
            text = str((error or {}).get("message") if isinstance(error, dict) else "") or str(
                obj.get("message") or error or kind
            )
            events = [Event("error", detail=text, rate=rate_from_text(text))]
            if kind == "turn.failed":
                events.append(Event("result", detail=text, is_error=True, subtype="turn_failed"))
            return events
        if kind in ("item.started", "item.completed"):
            item = obj.get("item") or {}
            shape = item.get("type")
            if shape == "command_execution":
                command = short(str(item.get("command") or ""), 300)
                if kind == "item.started":
                    return [Event("tool", tool="shell", detail=command)]
                if item.get("exit_code"):
                    return [
                        Event(
                            "tool_failed",
                            tool="shell",
                            detail=f"exit {item['exit_code']}  {command}",
                        )
                    ]
            elif shape == "file_change" and kind == "item.completed":
                paths = ", ".join(str(c.get("path", "")) for c in item.get("changes") or [])
                return [Event("tool", tool="edit", detail=short(paths, 300))]
            elif shape == "agent_message" and kind == "item.completed":
                return [Event("text", detail=str(item.get("text") or ""))]
        return []

    def preflight(self, cfg: Config, route: Route) -> str:
        return ""

    def structured(self, totals: Totals, launch: Launch) -> Any:
        if launch.output_file is not None and launch.output_file.is_file():
            value = extract_json(launch.output_file.read_text())
            if value is not None:
                return value
        return extract_json(totals.last_text)

    def cost(self, totals: Totals, route: Route, cfg: Config) -> tuple[float | None, str]:
        """A ChatGPT plan reports no cost; estimate only if the model is priced."""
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
