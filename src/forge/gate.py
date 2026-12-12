"""Running the gate: the project's command that must pass before a handoff."""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from forge.env import clean_env

TAIL_LINES = 60
TAIL_CHARS = 6000


@dataclass(frozen=True)
class GateResult:
    passed: bool
    exit_code: int  # 124 means it ran out of time
    seconds: float
    tail: str  # the end of the combined output
    command: str
    sha: str = ""

    @property
    def timed_out(self) -> bool:
        return self.exit_code == 124

    def summary(self) -> str:
        if self.passed:
            return f"gate passed in {self.seconds:.0f}s"
        if self.timed_out:
            return f"gate timed out after {self.seconds:.0f}s"
        return f"gate failed (exit {self.exit_code}) after {self.seconds:.0f}s"


def test_failure(result: GateResult) -> bool:
    """A failed test, as distinct from a runner or suite that did not start."""
    if result.exit_code != 1:
        return False
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.tail)
    if result.command.startswith("python3 -m unittest "):
        return bool(re.fullmatch(r"FAILED \(failures=[1-9]\d*\)", output.strip().split("\n")[-1]))
    if re.search(r"(?:^|[ /])vitest run\b", result.command):
        # A failed assertion alongside a suite load error is inconclusive.
        if re.search(
            r"(?m)^[ \t]*(?:[⎯─-]*[ \t]*Failed Suites?\s+[1-9]\d*\b|Errors?\s+[1-9]\d* errors?\b)",
            output,
        ):
            return False
        return bool(re.search(r"(?m)^\s*Tests\s+\d+ failed\b", output))
    if re.search(r"(?:^|[ /])pytest\b", result.command):
        # Counts in assertion messages are not pytest outcomes. At -qq only
        # the individual FAILED/ERROR lines survive.
        summary = output.strip().splitlines()[-1:] or [""]
        last = summary[0].strip("= ")
        if re.match(r"^\d+ \w+.* in [\d.]+s", last):
            return bool(re.search(r"\b[1-9]\d* failed\b", last)) and not re.search(
                r"\b[1-9]\d* errors?\b", last
            )
        return bool(re.search(r"(?m)^FAILED .+::", output)) and not re.search(
            r"(?m)^ERROR ", output
        )
    return True  # Custom commands agree to use 1 only for a failing test.


def tail(text: str) -> str:
    lines = text.splitlines()[-TAIL_LINES:]
    return "\n".join(lines)[-TAIL_CHARS:]


def run_gate(
    command: str,
    cwd: Path,
    *,
    timeout: int = 1200,
    env: dict[str, str] | None = None,
    sha: str = "",
    argv: list[str] | None = None,
) -> GateResult:
    """Run ``command`` with bash in ``cwd``, in its own process group.

    The environment is scrubbed (no tokens), and ``VIRTUAL_ENV`` is left out so
    that ``uv run`` uses the project's own environment and not forge's.
    """
    start = time.time()
    proc = subprocess.Popen(
        argv if argv is not None else ["bash", "-c", command],
        cwd=cwd,
        env=clean_env() if env is None else env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        output, _ = proc.communicate(timeout=timeout or None)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        output, _ = proc.communicate()
        code = 124
    return GateResult(
        passed=code == 0,
        exit_code=code,
        seconds=time.time() - start,
        tail=tail(output or ""),
        command=command,
        sha=sha,
    )
