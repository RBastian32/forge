"""Proof that the tests came first: the branch's new tests must fail on the base."""

from __future__ import annotations

import fnmatch
import shlex
import shutil
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from forge import gitops
from forge.gate import GateResult, run_gate, test_failure

DETAIL_CHARS = 1500


def is_test(path: str, patterns: Sequence[str]) -> bool:
    """True when ``path`` is a test file by the project's patterns."""
    return _matches(path, patterns)


def _matches(path: str, patterns: Sequence[str]) -> bool:
    name = path.rsplit("/", 1)[-1]
    for pat in patterns:
        if fnmatch.fnmatch(path, pat) or fnmatch.fnmatch(name, pat):
            return True
        if pat.endswith("/*") and path.startswith(pat[:-1]):
            return True
        if pat.endswith("/*") and ("/" + pat[:-1]) in "/" + path:
            return True
    return False


def new_test_files(cwd: Path, base: str, ref: str, patterns: Sequence[str]) -> list[str]:
    """Test files added or modified in ``base...ref``. Deleted files are left
    out, and so is a file that was only moved or copied: its content is not new."""
    raw = gitops.git(
        cwd, "diff", "--name-status", "-z", "-M", "-C", "--diff-filter=AMCR", f"{base}...{ref}"
    ).stdout
    parts = [p for p in raw.split("\0") if p]
    found: list[str] = []
    i = 0
    while i < len(parts):
        status = parts[i]
        if status[:1] in ("R", "C"):
            if i + 2 >= len(parts):
                break
            if status[1:] != "100":  # moved and changed: the new path holds new content
                found.append(parts[i + 2])
            i += 3
        else:
            if i + 1 >= len(parts):
                break
            found.append(parts[i + 1])
            i += 2
    return sorted(p for p in found if _matches(p, patterns))


@dataclass
class Proof:
    status: str  # proved | not-proved | no-tests | error
    tests: list[str]
    detail: str
    seconds: float = 0.0


def prove(
    cwd: Path,
    base: str,
    *,
    patterns: Sequence[str],
    command: str,
    timeout: int,
    scratch: Path,
    ref: str = "HEAD",
    setup: str = "",
    setup_timeout: int = 900,
    runner: Callable[..., GateResult] = run_gate,
) -> Proof:
    """``setup`` is the project's setup command (``uv sync``, ``npm ci``): it
    runs in the temporary checkout first, so that the tests fail there for what
    the base commit lacks and not for a missing environment."""
    try:
        files = new_test_files(cwd, base, ref, patterns)
    except gitops.GitError as exc:
        return Proof("error", [], f"Could not read the diff: {exc.output}"[:DETAIL_CHARS])
    if not files:
        return Proof("no-tests", [], "The change adds or modifies no test files.")
    tree: Path | None = None
    try:
        scratch.mkdir(parents=True, exist_ok=True)
        sha = gitops.head(cwd, f"{base}^{{commit}}")
        tree = scratch / f"tests-first-{sha[:9]}-{uuid.uuid4().hex}"
        # A copy that shares the project's objects, not a linked worktree: a
        # session's sandbox may not create folders in the project's .git, and
        # this writes nothing there.
        gitops.git(
            cwd, "clone", "-q", "--shared", "--no-checkout", str(gitops.common_dir(cwd)), str(tree)
        )
        gitops.git(tree, "checkout", "-q", "--detach", sha)
        if setup.strip():
            prepared = runner(setup, tree, timeout=setup_timeout)
            if prepared.exit_code != 0 or prepared.timed_out:
                return Proof(
                    "error",
                    files,
                    "The setup command failed in the base checkout.\n"
                    + prepared.tail[-(DETAIL_CHARS - 60) :],
                    prepared.seconds,
                )
        for rel in files:
            content = gitops.git(cwd, "show", f"{ref}:{rel}").stdout
            target = tree / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        cmd = command.format(files=" ".join(shlex.quote(f) for f in files))
        result = runner(cmd, tree, timeout=timeout)
    except gitops.GitError as exc:
        return Proof("error", files, f"git failed: {exc.output}"[:DETAIL_CHARS])
    except Exception as exc:  # noqa: BLE001 - the proof must report, not crash a handoff
        return Proof("error", files, f"The tests could not be run: {exc}"[:DETAIL_CHARS])
    finally:
        if tree is not None:
            shutil.rmtree(tree, ignore_errors=True)
    detail = result.tail[-DETAIL_CHARS:]
    if result.timed_out:
        return Proof("error", files, f"The tests timed out.\n{detail}".strip(), result.seconds)
    if result.exit_code != 0 and not test_failure(result):
        return Proof(
            "error",
            files,
            f"No reliable test failure (exit {result.exit_code}).\n{detail}",
            result.seconds,
        )
    if result.exit_code != 0:
        return Proof("proved", files, detail, result.seconds)
    return Proof("not-proved", files, detail, result.seconds)


def describe(proof: Proof) -> str:
    names = ", ".join(proof.tests[:5]) + (" ..." if len(proof.tests) > 5 else "")
    if proof.status == "proved":
        return f"Tests first: the new tests ({names}) fail on the base, as they should."
    if proof.status == "not-proved":
        return (
            f"Tests first NOT proved: the new tests ({names}) pass on the base commit, "
            "so they do not test the change. Write a test that fails without it."
        )
    if proof.status == "no-tests":
        return "Tests first: the change adds or modifies no test files."
    return f"Tests first could not be checked: {_reason(proof.detail)}"


def _reason(detail: str) -> str:
    """The line of an error that says why. When git failed that is its
    ``fatal:`` line (its first line only says what it was doing). Any other
    error (a timeout, a failed setup) is named by its own first line."""
    lines = [line.strip() for line in detail.strip().splitlines() if line.strip()]
    if lines and lines[0].startswith("git failed:"):
        for line in lines:
            if line.startswith(("fatal:", "error:")):
                return line
    return lines[0] if lines else "unknown error"
