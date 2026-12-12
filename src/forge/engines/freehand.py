"""FreeHand's pinned, ChatGPT-only coder. The model has no Forge or Git access."""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from forge import gitops
from forge.config import Config, Route
from forge.engines import pricing
from forge.engines._freehand_worker import SANDBOX, sandbox_command
from forge.engines.base import Launch, SessionSpec
from forge.events import Event, RateInfo, Totals
from forge.gate import GateResult, run_gate

DEFAULT_MODEL = "gpt-6.3-astra"
PACKAGE = "freehand-ai==0.1.5"
UNAVAILABLE = "FreeHand unavailable"
PROMPT = """You are a coding agent. Use bash in the assigned worktree.
The shell is offline. Git metadata, Forge state, and the session are private.
These instructions replace all Git, forge CLI, and handoff instructions in the brief.
Do not run git or forge. Implement the change and run the relevant local tests.
When ready for review, end with exactly one line listing the files to commit, e.g.
FORGE_HANDOFF {"summary":"Explain what changed and tests run","files":["src/example.py"]}
Use literal relative file paths. Forge will commit these files and run its normal gate.
If blocked, end with FORGE_PARK followed by the question for the human.
"""


def _command(cfg: Config) -> list[str]:
    return [cfg.engines.freehand.bin, "--offline", "--no-config", "--from", PACKAGE, "python", "-I"]


def _rates(cfg: Config, route: Route) -> dict[str, float]:
    try:
        row = pricing.price_of(route.model or DEFAULT_MODEL, cfg.paths.prices)
        if row:
            rates = {
                key: float(row[key]) / 1_000_000 for key in ("input", "output", "cached_input")
            }
            if all(math.isfinite(v) and v > 0 for v in rates.values()):
                return rates
    except (KeyError, ValueError, TypeError, AttributeError, OSError, OverflowError):
        pass
    return {}


def policy(cfg: Config, route: Route) -> str:
    budget, spend = cfg.budget.coder, cfg.spend
    if cfg.engines.freehand.sandbox != "on":
        return "FreeHand requires its sandbox"
    if budget.max_turns <= 0 or cfg.session_timeout("freehand") <= 0:
        return "FreeHand requires positive max_turns and session timeout"
    caps = (budget.max_usd, spend.per_day_usd, spend.per_bead_usd, spend.codex_day_usd)
    if not all(math.isfinite(v) for v in caps):
        return "FreeHand requires finite limits"
    if any(caps) and not _rates(cfg, route):
        return (
            "Set paths.prices with positive input, cached_input and output prices "
            f"for {route.model or DEFAULT_MODEL} to enforce USD limits"
        )
    return ""


class FreeHandEngine:
    name = "freehand"

    def preflight(self, cfg: Config, route: Route) -> str:
        if problem := policy(cfg, route):
            return problem
        if sys.platform != "darwin" or not Path(SANDBOX).is_file():
            return f"{UNAVAILABLE}: requires macOS sandbox-exec"
        check = (
            "from freehand.runtime import auth; from freehand.runtime.agent import Agent; "
            "import sys; sys.exit(0 if auth.Store().has_login() else 3)"
        )
        try:
            result = subprocess.run(
                [*_command(cfg), "-c", check],
                timeout=12,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if not result.returncode:
                return ""
        except (OSError, subprocess.TimeoutExpired):
            pass
        return f"{UNAVAILABLE}: check uvx and run uvx --from {PACKAGE} freehand login"

    def launch(self, spec: SessionSpec) -> Launch:
        if spec.role != "coder" or spec.max_turns <= 0:
            raise ValueError("FreeHand needs a turn-limited coder session")
        if problem := policy(spec.cfg, spec.route):
            raise ValueError(problem)
        rates = _rates(spec.cfg, spec.route)
        if spec.max_usd and not rates:
            raise ValueError("missing FreeHand prices")
        root = spec.work_dir.resolve()
        tree = spec.cwd.resolve()
        if tree.is_relative_to(root) or root.is_relative_to(tree):
            raise ValueError("FreeHand requires a separate private session directory")
        root.mkdir(mode=0o700, parents=True, exist_ok=False)
        cfg = {
            "workdir": str(tree),
            "model": spec.route.model or DEFAULT_MODEL,
            "provider": "openai-responses",
            "auth": "chatgpt",
            "reasoning_effort": spec.route.effort or "low",
            "max_turns": spec.max_turns,
            "max_cost_usd": spec.max_usd,
            "pricing_per_token": rates,
            "project_instructions": False,
            "status_line": False,
        }
        (root / "config.json").write_text(json.dumps(cfg))
        (root / "prompt.md").write_text(PROMPT)
        (root / "task.md").write_text(spec.prompt)
        worker = Path(__file__).with_name("_freehand_worker.py").resolve()
        return Launch([*_command(spec.cfg), str(worker), str(root)])

    def parse(self, obj: dict[str, Any]) -> list[Event]:
        kind = obj.get("type")
        if kind == "init":
            return [Event("init", model=obj["model"], external_id=obj["session"])]
        if kind == "tool":
            return [Event("tool", tool="bash", detail=obj["command"])]
        if kind == "model_call":
            inputs, cached, written = (
                int(obj.get(k) or 0)
                for k in ("input_tokens", "cached_tokens", "cache_write_tokens")
            )
            usage = Event(
                "usage",
                input_tokens=inputs,
                cached_tokens=cached,
                sent={
                    "input": max(0, inputs - cached - written),
                    "cache_read": cached,
                    "cache_write": written,
                },
                output_tokens=int(obj.get("output_tokens") or 0),
                thinking_tokens=int(obj.get("reasoning_tokens") or 0),
            )
            return [usage] if obj.get("purpose") == "compaction" else [Event("turn"), usage]
        if kind != "result":
            return []
        status = str(obj.get("status") or "error")
        summary = str(obj.get("summary") or "")
        subtype = {
            "stopped_max_turns": "error_max_turns",
            "stopped_max_cost": "error_max_budget_usd",
        }.get(status, status)
        events = []
        if status == "stopped_usage_limit":
            events.append(
                Event("error", detail=summary, rate=RateInfo(rejected=True, message=summary))
            )
        elif status == "error":
            events.append(Event("error", detail=summary))
        events.append(Event("result", detail=summary, subtype=subtype, is_error=status != "done"))
        return events

    def structured(self, totals: Totals, launch: Launch) -> Any:
        return None

    def cost(self, totals: Totals, route: Route, cfg: Config) -> tuple[float | None, str]:
        rates = _rates(cfg, route)
        if not rates or not totals.sent:
            return None, "unknown"
        amount = (
            (totals.sent.get("input", 0) + totals.sent.get("cache_write", 0)) * rates["input"]
            + totals.sent.get("cache_read", 0) * rates["cached_input"]
            + totals.output_tokens * rates["output"]
        )
        return amount, "estimated"


def confined_gate(command: str, cwd: Path, *, timeout: int, sha: str = "") -> GateResult:
    """Run tests on generated code with the same restrictions as the coder."""
    with tempfile.TemporaryDirectory() as scratch:
        argv, env = sandbox_command(cwd, Path(scratch), command)
        return run_gate(command, cwd, argv=argv, env=env, timeout=timeout, sha=sha)


def commit(tree: Path, payload: str) -> str:
    """Commit only explicitly named files. Leave unrelated edits and the index alone."""
    data = json.loads(payload)
    if not isinstance(data, dict) or not isinstance(data.get("summary"), str):
        raise ValueError("expected handoff summary and files")
    summary = str(data["summary"]).strip()
    paths = data.get("files")
    if not summary or not isinstance(paths, list) or not paths:
        raise ValueError("handoff needs a summary and file list")
    for path in paths:
        if (
            not isinstance(path, str)
            or not path
            or Path(path).is_absolute()
            or ".." in Path(path).parts
            or not Path(path).parts
            or Path(path).parts[0] in (".git", ".forge", ".beads", ".env")
            or (tree / path).is_dir()
            or not (tree / path).resolve().is_relative_to(tree.resolve())
        ):
            raise ValueError("unsafe handoff path")
    if not gitops.ok(tree, "diff", "--cached", "--quiet"):
        raise ValueError("index already contains staged changes")
    gitops.git(tree, "--literal-pathspecs", "add", "--", *paths)
    gitops.git(tree, "commit", "-q", "-m", summary)
    return summary
