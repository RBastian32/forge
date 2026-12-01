"""A fake engine binary: plays the part of ``claude``, ``codex`` or ``agy``.

It reads a plan from ``$FAKE_ENGINE_DIR/plan.json``, a list of rules:

    {"match": {"role": "coder", "bead": "tst-001", "n": 1}, "steps": [...]}

The first rule whose ``match`` fits this call is played (``n`` is the nth call
for that role and bead; every key is optional). Steps:

    {"say": "text"}                      the agent says something
    {"tool": "Bash", "command": "ls"}    a tool call that is only reported
    {"run": ["forge", "handoff"]}        a command that is really run in the cwd
    {"commit": {"path": "a.txt", "text": "x", "message": "work"}}
    {"write": {"path": "a.txt", "text": "x"}}
    {"sleep": 0.5}
    {"spawn": "sleep 600"}               a background child left behind
    {"ignore_int": true}                 do not die on SIGINT
    {"replay": "claude-ok.jsonl"}        print a fixture file as the whole stream
    {"result": {...}}                    the closing event (added if missing)
    {"exit": 3}

Each call is appended to ``calls.jsonl`` with its arguments and environment,
so tests can check flags and that no secret reached the session. The stream
is written in the dialect of the engine being faked.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures"


def out(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def flag(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None


class Dialect:
    def __init__(self, engine: str, argv: list[str]) -> None:
        self.engine = engine
        self.argv = argv
        self.turns = 0
        self.step = 0
        self.last_text = ""

    def start(self) -> None:
        if self.engine == "claude":
            out(
                {
                    "type": "system",
                    "subtype": "init",
                    "session_id": "fake-session",
                    "model": flag(self.argv, "--model") or "",
                    "cwd": os.getcwd(),
                }
            )
        elif self.engine == "codex":
            out({"type": "thread.started", "thread_id": "fake-thread"})
            out({"type": "turn.started"})
            self.turns = 1
        else:
            out(
                {
                    "event": "init",
                    "conversation_id": "fake-conv",
                    "init": {"model": flag(self.argv, "--model") or "", "cwd": os.getcwd()},
                }
            )

    def say(self, text: str) -> None:
        self.last_text = text
        if self.engine == "claude":
            self.turns += 1
            out(
                {
                    "type": "assistant",
                    "parent_tool_use_id": None,
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": text}],
                        "usage": {
                            "input_tokens": 10,
                            "output_tokens": 20,
                            "cache_read_input_tokens": 1000,
                            "cache_creation_input_tokens": 0,
                        },
                    },
                }
            )
        elif self.engine == "codex":
            out(
                {
                    "type": "item.completed",
                    "item": {"id": f"m{self.step}", "type": "agent_message", "text": text},
                }
            )
        else:
            self.turns += 1
            self.step += 1
            out(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": self.step,
                        "state": "ACTIVE",
                        "step_type": "agent_response",
                        "text_delta": text,
                    },
                }
            )
            out(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": self.step,
                        "state": "DONE",
                        "step_type": "agent_response",
                        "usage": {
                            "input_tokens": 10,
                            "output_tokens": 20,
                            "thinking_tokens": 0,
                            "cache_read_tokens": 1000,
                        },
                    },
                }
            )

    def tool(self, name: str, command: str, exit_code: int = 0) -> None:
        self.step += 1
        if self.engine == "claude":
            self.turns += 1
            key = "command" if name == "Bash" else "file_path"
            out(
                {
                    "type": "assistant",
                    "parent_tool_use_id": None,
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": f"t{self.step}",
                                "name": name,
                                "input": {key: command},
                            }
                        ],
                        "usage": {
                            "input_tokens": 10,
                            "output_tokens": 15,
                            "cache_read_input_tokens": 1200,
                            "cache_creation_input_tokens": 0,
                        },
                    },
                }
            )
        elif self.engine == "codex":
            item = {
                "id": f"c{self.step}",
                "type": "command_execution",
                "command": command,
                "exit_code": None,
                "status": "in_progress",
            }
            out({"type": "item.started", "item": item})
            out({"type": "item.completed", "item": {**item, "exit_code": exit_code}})
        else:
            info = {"name": "run_command", "parameters": {"CommandLine": command}}
            out(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": self.step,
                        "state": "ACTIVE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                        "tool_info": info,
                    },
                }
            )
            out(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": self.step,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                        "tool_info": {**info, "output": f"Command exited with code {exit_code}."},
                    },
                }
            )

    def result(self, spec: dict[str, Any]) -> None:
        text = spec.get("text", self.last_text or "Done.")
        structured = spec.get("structured")
        is_error = bool(spec.get("is_error", False))
        if self.engine == "claude":
            model = flag(self.argv, "--model") or "claude-sonnet-5-5"
            event: dict[str, Any] = {
                "type": "result",
                "subtype": spec.get("subtype", "success"),
                "is_error": is_error,
                "num_turns": spec.get("turns", max(self.turns, 1)),
                "total_cost_usd": spec.get("cost", 0.25),
                "result": text,
                "modelUsage": {
                    model: {
                        "inputTokens": 100,
                        "outputTokens": 800,
                        "cacheReadInputTokens": 20000,
                        "cacheCreationInputTokens": 500,
                    }
                },
            }
            if structured is not None:
                event["structured_output"] = structured
            if spec.get("api_error_status"):
                event["api_error_status"] = spec["api_error_status"]
            if spec.get("terminal_reason"):
                event["terminal_reason"] = spec["terminal_reason"]
            out(event)
        elif self.engine == "codex":
            last = json.dumps(structured) if structured is not None else text
            out(
                {
                    "type": "item.completed",
                    "item": {"id": "final", "type": "agent_message", "text": last},
                }
            )
            target = flag(self.argv, "-o")
            if target:
                Path(target).write_text(last)
            if is_error:
                out({"type": "turn.failed", "error": {"message": text}})
            else:
                out(
                    {
                        "type": "turn.completed",
                        "usage": {
                            "input_tokens": 30000,
                            "cached_input_tokens": 25000,
                            "output_tokens": 900,
                            "reasoning_output_tokens": 200,
                        },
                    }
                )
        else:
            res: dict[str, Any] = {
                "status": "ERROR" if is_error else "SUCCESS",
                "response": text,
                "num_turns": spec.get("turns", max(self.turns, 1)),
                "usage": {"output_tokens": 700, "thinking_tokens": 100, "cache_read_tokens": 900},
            }
            if structured is not None:
                res["structured_output"] = structured
            out({"event": "result", "result": res})


def pick(
    plan: list[dict[str, Any]], facts: dict[str, Any], prompt: str = ""
) -> list[dict[str, Any]]:
    """The steps of the first rule that fits. ``contains`` in a match is a text
    that must appear in the session's prompt (for beads whose id a test cannot
    know in advance)."""
    for rule in plan:
        match = dict(rule.get("match", {}))
        needle = match.pop("contains", None)
        if needle is not None and needle not in prompt:
            continue
        if all(facts.get(k) == v for k, v in match.items()):
            return list(rule.get("steps", []))
    return []


def main(engine: str, argv: list[str]) -> int:
    root = Path(os.environ.get("FAKE_ENGINE_DIR", "."))
    root.mkdir(parents=True, exist_ok=True)
    role = os.environ.get("FORGE_ROLE", "")
    bead = os.environ.get("FORGE_BEAD", "")
    counts_path = root / "counts.json"
    counts = json.loads(counts_path.read_text()) if counts_path.exists() else {}
    key = f"{role}:{bead}"
    counts[key] = counts.get(key, 0) + 1
    counts_path.write_text(json.dumps(counts))
    facts = {"role": role, "bead": bead, "engine": engine, "n": counts[key]}
    with (root / "calls.jsonl").open("a") as fh:
        fh.write(
            json.dumps({**facts, "argv": argv, "cwd": os.getcwd(), "env": dict(os.environ)}) + "\n"
        )
    plan_path = root / "plan.json"
    plan = json.loads(plan_path.read_text()) if plan_path.exists() else []
    steps = pick(plan, facts, "\n".join(argv))

    dialect = Dialect(engine, argv)
    code = 0
    replayed = False
    saw_result = False
    for step in steps:
        if "replay" in step:
            sys.stdout.write((FIXTURES / step["replay"]).read_text())
            sys.stdout.flush()
            replayed = True
            continue
        if not replayed and dialect.step == 0 and dialect.turns == 0 and not saw_result:
            dialect.start()
            replayed = True  # the stream has started
        if "ignore_int" in step:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        elif "say" in step:
            dialect.say(step["say"])
        elif "tool" in step:
            dialect.tool(step["tool"], step.get("command", ""))
        elif "run" in step:
            proc = subprocess.run(step["run"], capture_output=True, text=True)
            (root / "runs.jsonl").open("a").write(
                json.dumps(
                    {
                        "cmd": step["run"],
                        "code": proc.returncode,
                        "out": proc.stdout,
                        "err": proc.stderr,
                        **facts,
                    }
                )
                + "\n"
            )
            dialect.tool("Bash", " ".join(step["run"]), proc.returncode)
        elif "commit" in step:
            spec = step["commit"]
            path = Path(spec["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(spec.get("text", "x\n"))
            subprocess.run(["git", "add", "-A"], check=True)
            subprocess.run(["git", "commit", "-q", "-m", spec.get("message", "work")], check=True)
            dialect.tool("Write", str(path))
        elif "write" in step:
            path = Path(step["write"]["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(step["write"].get("text", ""))
            dialect.tool("Write", str(path))
        elif "sleep" in step:
            time.sleep(float(step["sleep"]))
        elif "spawn" in step:
            child = subprocess.Popen(step["spawn"], shell=True)
            (root / "spawned.pid").write_text(str(child.pid))
        elif "result" in step:
            dialect.result(step["result"])
            saw_result = True
        elif "exit" in step:
            code = int(step["exit"])
    if not steps:
        dialect.start()
        dialect.say("Nothing to do.")
    if not saw_result and not any("replay" in s for s in steps) and code == 0:
        dialect.result({})
    return code
