"""Mutation testing for hard beads: surviving mutants become findings.

A mutation tool (for example mutmut) changes the code a bead touched and runs
the tests. A mutant that survives means the tests still pass with the code
changed, so they do not pin its behaviour down. forge reports each one as a P1
finding, which informs the reviewer and the human but does not block a merge.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge.config import Config
from forge.contextpack import is_test
from forge.findings import Finding
from forge.gate import GateResult, run_gate

NOT_INSTALLED = ("command not found", "No module named", "not found: mutmut")
MAX_RANGE = 5000
SPEC = "The bead's tests must fail when the code is wrong."

_SECTION = re.compile(
    r"^\W*(Survived|Killed|Timed out|Timeout|Suspicious|Skipped|Untested|No tests)\b", re.I
)
_BLOCK = re.compile(r"^-{2,}\s*(.+?)\s*\(\d+\)\s*-{2,}$")
_IDS = re.compile(r"^\d+(?:\s*-\s*\d+)?(?:\s*,\s*\d+(?:\s*-\s*\d+)?)*$")
_NEW = re.compile(r"^\s*([\w.ǁ]+__mutmut_\d+)\s*:\s*(\w[\w ]*?)\s*$")


@dataclass
class MutationResult:
    status: str  # ok, skipped or error
    survivors: list[dict[str, Any]] = field(default_factory=list)
    detail: str = ""
    seconds: float = 0.0


def applies(cfg: Config, tier: str) -> bool:
    return cfg.mutation.enabled and tier in cfg.mutation.tiers


def target_files(
    cwd: Path,
    base: str,
    ref: str,
    test_patterns: Sequence[str],
    suffixes: Sequence[str] = (".py",),
) -> list[str]:
    """Files added or modified in ``base...ref`` that are not tests and still
    exist at ``ref``."""
    proc = subprocess.run(
        ["git", "diff", "--name-only", "-z", "--no-renames", "--diff-filter=AM", f"{base}...{ref}"],
        cwd=cwd,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    if proc.returncode != 0:
        return []
    found = []
    for name in sorted(proc.stdout.split("\0")):
        if not name or not name.endswith(tuple(suffixes)) or is_test(name, test_patterns):
            continue
        exists = subprocess.run(
            ["git", "cat-file", "-e", f"{ref}:{name}"],
            cwd=cwd,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )
        if exists.returncode == 0:
            found.append(name)
    return found


def _ids(text: str) -> list[str]:
    out: list[str] = []
    for part in text.split(","):
        part = part.strip()
        if "-" in part:
            lo, _, hi = part.partition("-")
            first, last = int(lo), int(hi)
            if first <= last and last - first < MAX_RANGE:
                out.extend(str(n) for n in range(first, last + 1))
        elif part:
            out.append(str(int(part)))
    return out


def _module_file(module: str, cwd: Path | None) -> str:
    """The file a dotted module name maps to, else the module name itself."""
    if cwd is not None:
        rel = module.replace(".", "/")
        for root in ("", "src/"):
            for candidate in (f"{root}{rel}.py", f"{root}{rel}/__init__.py"):
                if (cwd / candidate).is_file():
                    return candidate
    return module


def parse_survivors(output: str, *, cwd: Path | None = None) -> list[dict[str, Any]]:
    """The surviving mutants in the text of ``mutmut results``.

    Two shapes are understood: the older one, with a ``Survived`` heading and
    ``---- file.py (N) ----`` blocks of ids such as ``1-3, 7``, and the newer
    one, with ``<module>.x_<function>__mutmut_<n>: survived`` lines. The older
    one has no line numbers (``line`` is 0). With ``cwd``, a dotted module of
    the newer shape is mapped to its file when that file exists.
    """
    survivors: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def keep(mutant_id: str, file: str) -> None:
        if (file, mutant_id) not in seen:
            seen.add((file, mutant_id))
            survivors.append({"id": mutant_id, "file": file, "line": 0})

    section = ""
    block = ""
    for raw in output.splitlines():
        line = raw.strip()
        new = _NEW.match(raw)
        if new:
            if new.group(2).lower() == "survived":
                name = new.group(1)
                module = name.rsplit(".", 1)[0] if "." in name else ""
                keep(name, _module_file(module, cwd) if module else name)
            continue
        head = _SECTION.match(line)
        if head and not line.startswith("-"):
            section = head.group(1).lower()
            block = ""
            continue
        found = _BLOCK.match(line)
        if found:
            block = found.group(1)
            continue
        if section == "survived" and block and _IDS.match(line):
            for mutant_id in _ids(line):
                keep(mutant_id, block)
    return survivors


def _not_installed(result: GateResult, text: str = "") -> bool:
    body = f"{result.tail}\n{text}"
    return result.exit_code == 127 or any(marker in body for marker in NOT_INSTALLED)


def run(
    cwd: Path,
    base: str,
    *,
    command: str,
    results: str,
    timeout: int,
    test_patterns: Sequence[str],
    ref: str = "HEAD",
    runner: Callable[..., GateResult] = run_gate,
) -> MutationResult:
    """Mutate the files the branch changed, run the tests, list the survivors."""
    targets = target_files(cwd, base, ref, test_patterns)
    if not targets:
        return MutationResult("skipped", [], "no changed source files to mutate")
    files = ",".join(shlex.quote(t) for t in targets)
    ran = runner(command.format(files=files), cwd, timeout=timeout)
    seconds = ran.seconds
    if _not_installed(ran):
        return MutationResult("skipped", [], "the mutation tool is not installed", seconds)
    if ran.timed_out:
        return MutationResult("error", [], f"mutation run timed out after {timeout}s", seconds)

    # The tail of a gate run is short, so the listing goes to a file when it can.
    fd, name = tempfile.mkstemp(prefix="forge-mutation-", suffix=".txt")
    os.close(fd)
    try:
        listed = runner(f"{results} > {shlex.quote(name)} 2>&1", cwd, timeout=timeout)
        seconds += listed.seconds
        text = Path(name).read_text(errors="replace")
    finally:
        with contextlib.suppress(OSError):
            os.unlink(name)
    if not text.strip():
        text = listed.tail
    if _not_installed(listed, text):
        return MutationResult("skipped", [], "the mutation tool is not installed", seconds)
    survivors = parse_survivors(text, cwd=cwd)
    if not survivors and (ran.exit_code not in (0, 1, 2) or "Traceback" in ran.tail):
        return MutationResult(
            "error", [], f"mutation run exited {ran.exit_code}:\n{ran.tail}", seconds
        )
    count = len(survivors)
    detail = f"{count} surviving mutant{'s' if count != 1 else ''} in {len(targets)} file(s)"
    return MutationResult("ok", survivors, detail, seconds)


def as_findings(
    survivors: list[dict[str, Any]], *, round_no: int, start: int, max_findings: int
) -> list[Finding]:
    """One P1 finding per survivor, with a last one for the rest when cut.

    ``start`` is the number of the first id (``r<round>-<start>``). The list
    never has more than ``max_findings`` entries.
    """

    def make(n: int, file: str, line: int, title: str, problem: str, evidence: str) -> Finding:
        return Finding(
            id=f"r{round_no}-{n}",
            file=file,
            line=line,
            severity="P1",
            title=title,
            problem=problem,
            evidence=evidence,
            spec=SPEC,
            kind="new",
            round=round_no,
            reported_severity="P1",
        )

    limit = max(max_findings, 0)
    cut = len(survivors) > limit
    shown = survivors[: limit - 1] if cut and limit >= 2 else survivors[:limit]
    findings = []
    for offset, mutant in enumerate(shown):
        file, line = str(mutant.get("file", "")), int(mutant.get("line") or 0)
        mutant_id = str(mutant.get("id", ""))
        where = f"{file}:{line}" if line else file
        findings.append(
            make(
                start + offset,
                file,
                line,
                f"A mutant survives in {where}",
                "The tests still pass when this code is changed, so they do not pin its "
                "behaviour down.",
                f"Mutant {mutant_id} survived. See the change with `mutmut show {mutant_id}`.",
            )
        )
    rest = len(survivors) - len(shown)
    if cut and limit >= 2 and rest > 0:
        files = sorted({str(m.get("file", "")) for m in survivors[len(shown) :]})
        findings.append(
            make(
                start + len(shown),
                files[0] if len(files) == 1 else "",
                0,
                f"and {rest} more mutants survive",
                "The tests still pass when this code is changed, so they do not pin its "
                f"behaviour down. {rest} more mutants survived than are listed here.",
                "Run `mutmut results` to list them all.",
            )
        )
    return findings
