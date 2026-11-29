"""Flaky tests: rerun a failing gate once, and keep a list of what flaked."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from forge.gate import GateResult, run_gate
from forge.records import read_json, write_json_atomic

_PYTEST = re.compile(r"^(?:FAILED|ERROR)\s+(\S.*?)(?:\s+-\s.*)?$")
_UNITTEST = re.compile(r"^(?:FAIL|ERROR):\s+(\S+)\s+\(([^)]+)\)")


def failed_tests(output: str) -> list[str]:
    """Test ids named by a gate's output, unique and in order."""
    seen: dict[str, None] = {}
    for line in output.splitlines():
        line = line.strip()
        m = _PYTEST.match(line)
        if m:
            seen.setdefault(m.group(1))
            continue
        m = _UNITTEST.match(line)
        if m:
            seen.setdefault(f"{m.group(2)}.{m.group(1)}")
    return list(seen)


class FlakyList:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict[str, dict[str, Any]]:
        data = read_json(self.path, {})
        rows = data.get("tests") if isinstance(data, dict) else None
        if not isinstance(rows, dict):
            return {}
        return {k: v for k, v in rows.items() if isinstance(k, str) and isinstance(v, dict)}

    def known(self) -> set[str]:
        return set(self._load())

    def record(self, tests: Iterable[str], *, sha: str = "", now: float | None = None) -> list[str]:
        ts = time.time() if now is None else now
        rows = self._load()
        new: list[str] = []
        for test in dict.fromkeys(tests):
            row = rows.get(test)
            if row is None:
                rows[test] = {"count": 1, "first_seen": ts, "last_seen": ts, "sha": sha}
                new.append(test)
            else:
                count = row.get("count")
                row["count"] = (count if isinstance(count, int) else 0) + 1
                row["last_seen"] = ts
                if sha:
                    row["sha"] = sha
        if new or rows:
            write_json_atomic(self.path, {"tests": rows})
        return new

    def forget(self, test: str) -> bool:
        rows = self._load()
        if test not in rows:
            return False
        del rows[test]
        write_json_atomic(self.path, {"tests": rows})
        return True

    def entries(self) -> list[dict[str, Any]]:
        out = []
        for test, row in sorted(self._load().items()):
            out.append(
                {
                    "test": test,
                    "count": row.get("count", 0),
                    "first_seen": row.get("first_seen", 0),
                    "last_seen": row.get("last_seen", 0),
                    "sha": row.get("sha", ""),
                }
            )
        return out


def run_gate_with_rerun(
    command: str,
    cwd: Path,
    *,
    timeout: int,
    flaky: FlakyList | None = None,
    rerun: bool = True,
    sha: str = "",
    runner: Callable[..., GateResult] = run_gate,
) -> tuple[GateResult, dict[str, Any]]:
    first = runner(command, cwd, timeout=timeout, sha=sha)
    if first.passed:
        return first, {"reruns": 0, "flaky": []}
    if not rerun or first.timed_out:
        return first, {"reruns": 0, "flaky": []}
    second = runner(command, cwd, timeout=timeout, sha=sha)
    if second.passed:
        names = failed_tests(first.tail)
        if flaky is not None and names:
            flaky.record(names, sha=sha)
        return replace(second, seconds=first.seconds + second.seconds), {
            "reruns": 1,
            "flaky": names,
        }
    return second, {"reruns": 1, "flaky": []}


def only_known_flaky(result: GateResult, flaky: FlakyList) -> bool:
    if result.passed:
        return False
    names = failed_tests(result.tail)
    return bool(names) and set(names) <= flaky.known()


def cmd_flaky(args: Any) -> Any:
    from forge import cli
    from forge.api import Result

    project = cli._project(args)
    flaky = FlakyList(project.cfg.forge_dir / "flaky.json")
    if args.action == "forget":
        cli._human_only(args, "flaky forget")
        if not args.test:
            raise cli.UsageError("forge flaky forget <test>")
        if flaky.forget(args.test):
            return Result(True, f"{args.test} is no longer on the flaky list.")
        return Result.fail(f"{args.test} is not on the flaky list.", 1)
    entries = flaky.entries()
    if not entries:
        return Result(True, "No flaky tests recorded.", data={"tests": []})
    lines = [f"{e['count']:>3}x  {e['test']}" for e in entries]
    return Result(True, "\n".join(lines), data={"tests": entries})


def register(add: Any) -> None:
    p = add("flaky", cmd_flaky, "List the tests that passed on a rerun, or forget one (human).")
    p.add_argument("action", nargs="?", default="list", choices=("list", "forget"))
    p.add_argument("test", nargs="?")
