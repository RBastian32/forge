"""Claude Code, in the cloud or pointed at the local model.

The local profile is the same CLI with a different environment: the recipe
from ``~/.local/bin/ai-study`` (base URL, token, every model variable, the
context size and a separate config directory).
"""

from __future__ import annotations

import json
import os
from typing import Any

from forge import sandbox
from forge.config import Config, Route
from forge.engines import pricing
from forge.engines.base import Launch, SessionSpec, extract_json
from forge.events import Event, RateInfo, Totals, short
from forge.ratelimit import rate_from_text

# A scheduled wakeup keeps `claude -p` alive after its final result. The rest
# reach outside the worktree in ways the sandbox does not cover: other
# sessions, cloud agents, the user's phone and their design files.
DISALLOWED_TOOLS = (
    "ScheduleWakeup",
    "CronCreate",
    "RemoteTrigger",
    "SendMessage",
    "PushNotification",
    "DesignSync",
)
DEFAULT_MODEL = "claude-sonnet-5-5"
# A role with no tools reads its brief and answers: it is not a coding agent,
# so it does not get Claude Code's own (long) system prompt either.
PLAIN_SYSTEM_PROMPT = (
    "You are one step in an automated software pipeline that no person watches. "
    "The message holds everything you need: read it, do what it asks, and give the "
    "answer in the form it asks for. Write plainly."
)
# Sections of the prompt that differ per worktree or per start stop sessions
# from reading each other's cached prompt; these two are not needed here.
LEAN_ENV = {
    "CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
}


def _tool_detail(name: str, data: dict[str, Any]) -> str:
    for key in ("command", "file_path", "pattern", "skill", "description", "path", "url", "query"):
        if data.get(key):
            return short(str(data[key]), 300)
    return short(json.dumps(data), 200) if data else ""


def _rate(info: dict[str, Any]) -> RateInfo:
    windows = info.get("unifiedWindows") or {}

    def window(name: str, key: str) -> Any:
        value = (windows.get(name) or {}).get(key)
        return float(value) if isinstance(value, (int, float)) else None

    kind = str(info.get("rateLimitType") or "")
    five, seven = window("five_hour", "utilization"), window("seven_day", "utilization")
    utilization = info.get("utilization")
    if isinstance(utilization, (int, float)):
        if kind == "five_hour" and five is None:
            five = float(utilization)
        if kind == "seven_day" and seven is None:
            seven = float(utilization)
    resets = info.get("resetsAt")
    return RateInfo(
        rejected=info.get("status") == "rejected",
        resets_at=float(resets) if isinstance(resets, (int, float)) else None,
        window=kind,
        five_hour=five,
        seven_day=seven,
        five_hour_resets_at=window("five_hour", "resetsAt"),
        seven_day_resets_at=window("seven_day", "resetsAt"),
    )


class ClaudeEngine:
    def __init__(self, name: str = "claude") -> None:
        self.name = name
        self.local = name == "claude-local"

    # ---- command ------------------------------------------------------------
    def model(self, spec: SessionSpec) -> str:
        if self.local:
            return spec.route.model or spec.cfg.local.model
        return spec.route.model or DEFAULT_MODEL

    def launch(self, spec: SessionSpec) -> Launch:
        cfg = spec.cfg
        settings = cfg.engines.get(self.name)
        model = self.model(spec)
        argv = [settings.bin or "claude", "-p", spec.prompt, "--model", model]
        if spec.route.effort:
            argv += ["--effort", spec.route.effort]
        # Unattended: no prompts. Auto mode does not work on local models, and
        # confinement comes from the sandbox and deny rules in the settings.
        argv += ["--permission-mode", "bypassPermissions"]
        argv += ["--disallowedTools", *DISALLOWED_TOOLS]
        if not cfg.sandbox.mcp:
            # No MCP servers and no claude.ai connectors: with permissions
            # bypassed, a session could otherwise act on the user's Drive.
            argv += ["--strict-mcp-config"]
        lean = settings.lean
        if lean:
            tools = cfg.tools.role(spec.role)
            if spec.skills and "Skill" not in tools:
                tools.append("Skill")
            # One argument: "" means no built-in tools at all.
            argv += ["--tools", ",".join(tools)]
            if tools:
                argv += ["--exclude-dynamic-system-prompt-sections"]
            else:
                argv += ["--system-prompt", PLAIN_SYSTEM_PROMPT]
        argv += ["--verbose", "--output-format", "stream-json"]
        if spec.resume:
            argv += ["--resume", spec.resume]
        if spec.max_turns:
            argv += ["--max-turns", str(spec.max_turns)]
        if spec.max_usd and not self.local:
            argv += ["--max-budget-usd", f"{spec.max_usd:g}"]
        if spec.schema is not None:
            argv += ["--json-schema", json.dumps(spec.schema)]
        spec.work_dir.mkdir(parents=True, exist_ok=True)
        settings_path = spec.work_dir / "settings.json"
        settings_path.write_text(
            json.dumps(
                sandbox.claude_settings(cfg, spec.cwd, sandbox=settings.sandbox == "on"), indent=2
            )
        )
        argv += ["--settings", str(settings_path), "--setting-sources", "user"]
        env: dict[str, str] = dict(LEAN_ENV) if lean else {}
        if self.local:
            local = cfg.local
            env |= {
                "ANTHROPIC_BASE_URL": local.base_url,
                "ANTHROPIC_AUTH_TOKEN": "ollama",
                "ANTHROPIC_API_KEY": "",
                "ANTHROPIC_MODEL": model,
                "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
                "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
                "CLAUDE_CODE_SUBAGENT_MODEL": model,
                "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(local.max_context_tokens),
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "CLAUDE_CONFIG_DIR": os.path.expanduser(local.config_dir),
            }
        return Launch(argv=argv, env=env)

    def preflight(self, cfg: Config, route: Route) -> str:
        """A check to run before the first session on a route ("" when fine)."""
        return ""

    # ---- stream --------------------------------------------------------------
    def parse(self, obj: dict[str, Any]) -> list[Event]:
        kind = obj.get("type")
        if kind == "system":
            sub = obj.get("subtype")
            if sub == "init":
                return [
                    Event(
                        "init",
                        model=str(obj.get("model") or ""),
                        cwd=str(obj.get("cwd") or ""),
                        external_id=str(obj.get("session_id") or ""),
                    )
                ]
            if sub == "thinking_tokens":
                return [Event("usage", thinking_tokens=int(obj.get("estimated_tokens_delta") or 0))]
            return []
        if kind == "rate_limit_event":
            return [Event("rate", rate=_rate(obj.get("rate_limit_info") or {}))]
        if kind == "assistant":
            return self._assistant(obj)
        if kind == "result":
            usage = {
                str(model): {k: int(v) for k, v in tokens.items() if isinstance(v, (int, float))}
                for model, tokens in (obj.get("modelUsage") or {}).items()
                if isinstance(tokens, dict)
            }
            cost = obj.get("total_cost_usd")
            status = obj.get("api_error_status")
            whole = obj.get("usage") or {}
            sent = {
                "input": int(whole.get("input_tokens") or 0),
                "cache_write": int(whole.get("cache_creation_input_tokens") or 0),
                "cache_read": int(whole.get("cache_read_input_tokens") or 0),
            }
            return [
                Event(
                    "result",
                    detail=str(obj.get("result") or ""),
                    is_error=bool(obj.get("is_error")),
                    subtype=str(obj.get("subtype") or ""),
                    cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
                    turns=obj.get("num_turns") if isinstance(obj.get("num_turns"), int) else None,
                    structured=obj.get("structured_output"),
                    model_usage=usage,
                    sent=sent if any(sent.values()) else {},
                    api_status=status if isinstance(status, int) else None,
                    terminal=str(obj.get("terminal_reason") or ""),
                )
            ]
        return []

    def _assistant(self, obj: dict[str, Any]) -> list[Event]:
        message = obj.get("message") or {}
        top_level = not obj.get("parent_tool_use_id")
        events: list[Event] = [Event("turn")] if top_level else []
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "tool_use":
                name = str(block.get("name") or "?")
                events.append(
                    Event("tool", tool=name, detail=_tool_detail(name, block.get("input") or {}))
                )
            elif block_type == "text" and top_level:
                events.append(Event("text", detail=str(block.get("text") or "")))
            elif block_type == "thinking" and top_level:
                events.append(Event("thinking", detail=short(str(block.get("thinking") or ""))))
        usage = message.get("usage") or {}
        if top_level and usage:
            cached = int(usage.get("cache_read_input_tokens") or 0)
            events.append(
                Event(
                    "usage",
                    output_tokens=int(usage.get("output_tokens") or 0),
                    input_tokens=int(usage.get("input_tokens") or 0)
                    + cached
                    + int(usage.get("cache_creation_input_tokens") or 0),
                    cached_tokens=cached,
                )
            )
        if obj.get("error"):
            text = " ".join(
                str(b.get("text") or "")
                for b in message.get("content") or []
                if isinstance(b, dict)
            )
            rate = rate_from_text(text) if obj.get("error") == "rate_limit" else None
            if obj.get("error") == "rate_limit" and rate is None:
                rate = RateInfo(rejected=True, message=text)
            events.append(Event("error", detail=text or str(obj.get("error")), rate=rate))
        return events

    # ---- results --------------------------------------------------------------
    def structured(self, totals: Totals, launch: Launch) -> Any:
        if totals.structured is not None:
            return totals.structured
        return extract_json(totals.result_text or totals.last_text)

    def cost(self, totals: Totals, route: Route, cfg: Config) -> tuple[float | None, str]:
        if self.local:
            return 0.0, "local"
        if totals.cost_usd is not None:
            return totals.cost_usd, "reported"
        estimated = pricing.estimate_usage(totals.model_usage, cfg.paths.prices)
        return estimated, "estimated" if estimated is not None else "unknown"


class FwEngine(ClaudeEngine):
    """Claude Code on a Fireworks model, through the ``fw`` launcher.

    ``fw --model M -- <claude arguments>`` starts Claude Code against the
    Fireworks endpoint; fw sets the model itself and rejects ``--model`` after
    the ``--``. Claude Code prices such a session as if it ran on Anthropic's
    models, so the cost is estimated from the price table instead.
    """

    def __init__(self) -> None:
        super().__init__("fw")

    def model(self, spec: SessionSpec) -> str:
        return spec.route.model

    def launch(self, spec: SessionSpec) -> Launch:
        launch = super().launch(spec)
        argv = launch.argv
        model_at = argv.index("--model")
        model = argv[model_at + 1]
        rest = argv[1:model_at] + argv[model_at + 2 :]
        if "--max-budget-usd" in rest:
            at = rest.index("--max-budget-usd")
            del rest[at : at + 2]  # the client-side figure is wrong on Fireworks
        fw_bin = spec.cfg.engines.fw.bin or "fw"
        return Launch(argv=[fw_bin, "--model", model, "--", *rest], env=launch.env)

    def preflight(self, cfg: Config, route: Route) -> str:
        """``fw --check``: the key and the model are set up. Calls no model."""
        import subprocess

        fw_bin = cfg.engines.fw.bin or "fw"
        try:
            proc = subprocess.run(
                [fw_bin, "--model", route.model, "--check"],
                capture_output=True,
                text=True,
                timeout=30,
                stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            return f"{fw_bin} is not on PATH (usually ~/.local/bin/fw)"
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"{fw_bin} --check failed: {exc}"
        if proc.returncode != 0:
            return (
                f"fw --model {route.model} --check failed: {(proc.stderr or proc.stdout).strip()}"
            )
        return ""

    def cost(self, totals: Totals, route: Route, cfg: Config) -> tuple[float | None, str]:
        usage = totals.model_usage
        if usage:
            estimated = pricing.estimate_usage(usage, cfg.paths.prices)
            if estimated is None:
                # Claude Code may report the usage under its own model alias.
                merged = {route.model: _sum_usage(usage)}
                estimated = pricing.estimate_usage(merged, cfg.paths.prices)
            return estimated, "estimated" if estimated is not None else "unknown"
        return None, "unknown"


def _sum_usage(usage: dict[str, dict[str, int]]) -> dict[str, int]:
    total: dict[str, int] = {}
    for tokens in usage.values():
        for key, value in tokens.items():
            total[key] = total.get(key, 0) + value
    return total
