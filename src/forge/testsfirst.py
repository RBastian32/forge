"""Proof that the tests came first: the branch's new tests must fail on the base."""

from __future__ import annotations

import fnmatch
import os
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from forge import gitops
from forge.gate import GateResult, run_gate

DETAIL_CHARS = 1500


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
    """Test files added or modified in ``base...ref`` (deleted ones excluded)."""
    raw = gitops.git(
        cwd, "diff", "--name-only", "-z", "--diff-filter=AMCR", f"{base}...{ref}"
    ).stdout
    return sorted(p for p in raw.split("\0") if p and _matches(p, patterns))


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
    runner: Callable[..., GateResult] = run_gate,
) -> Proof:
    try:
        files = new_test_files(cwd, base, ref, patterns)
    except gitops.GitError as exc:
        return Proof("error", [], f"Could not read the diff: {exc.output}"[:DETAIL_CHARS])
    if not files:
        return Proof("no-tests", [], "The change adds or modifies no test files.")
    scratch.mkdir(parents=True, exist_ok=True)
    short = gitops.short(cwd, base)
    tree = scratch / f"tests-first-{short}-{os.getpid()}"
    created = False
    try:
        gitops.git(cwd, "worktree", "add", "--detach", str(tree), base)
        created = True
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
        if created or tree.exists():
            gitops.git(cwd, "worktree", "remove", "--force", str(tree), check=False)
        gitops.git(cwd, "worktree", "prune", check=False)
    detail = result.tail[-DETAIL_CHARS:]
    if result.timed_out:
        return Proof("error", files, f"The tests timed out.\n{detail}".strip(), result.seconds)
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
    lines = proof.detail.strip().splitlines()
    return f"Tests first could not be checked: {lines[0] if lines else 'unknown error'}"
