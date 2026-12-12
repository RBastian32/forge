"""A finding blocks when a test proves it: forge runs the reviewer's test.

The reviewer may attach a new test file to a finding. Before anything is
ruled, forge runs that file itself, on the commit under review and on the
commit the change started from:

* it fails here and passes on the base: the change broke something. The
  finding blocks, and no judge is asked.
* it fails here and on the base: the defect was there before. A follow-up.
* it fails here and cannot run on the base: it tests new behaviour. A model
  still has to say whether the test asserts what the spec asks; that finding
  goes to the judge with the proof attached.
* it passes, cannot run, or there is none: the finding is listed, not blocking
  (``[review] require_repro = "require"``), unless the reviewer said why no
  test can show it (``UNTESTABLE: ...``), which goes to the judge as before.

The test is kept with the bead. The coder gets it with the finding, and from
the second round forge runs the kept copy again: when every such test passes,
the round is over without a reviewer session.
"""

from __future__ import annotations

import shlex
from pathlib import Path, PurePosixPath

from forge import findings, gitops
from forge.api import Project
from forge.beads import Bead
from forge.config import Config, parse_duration
from forge.findings import Finding, Review
from forge.gate import run_gate, test_failure

UNTESTABLE = "UNTESTABLE"
BLOCKS_REASON = "Proved by a test that passes on the base and fails on this change."
OLD_REASON = "The test fails on the base too: this change did not cause it."


def enabled(cfg: Config) -> bool:
    return cfg.review.require_repro != "off" and "{file}" in cfg.review.repro_command


def safe_path(worktree: Path, name: str) -> Path | None:
    """The test file inside the worktree, or None for a path that leaves it."""
    if not name or name.startswith(("/", "~")) or ".." in PurePosixPath(name).parts:
        return None
    path = worktree / name
    try:
        path.resolve().relative_to(worktree.resolve())
    except ValueError:
        return None
    return path


def run_test(cfg: Config, worktree: Path, name: str) -> str:
    """``fails``, ``passes``, ``broken`` or ``missing`` for one test file."""
    path = safe_path(worktree, name)
    if path is None or not path.is_file():
        return "missing"
    command = cfg.review.repro_command.format(file=shlex.quote(name))
    result = run_gate(command, worktree, timeout=parse_duration(cfg.review.repro_timeout))
    if result.passed:
        return "passes"
    return "fails" if test_failure(result) else "broken"


def kept(bead_dir: Path, finding: Finding) -> Path:
    """Where forge keeps its own copy of a finding's test."""
    return bead_dir / "repro" / f"{finding.id}-{Path(finding.repro_file).name}"


def untestable(finding: Finding) -> bool:
    return finding.evidence.lstrip().upper().startswith(UNTESTABLE)


def check_review(project: Project, bead: Bead, worktree: Path) -> list[str]:
    """Run the tests of the proposed findings and act on what they show.

    Returns one line per finding for the dispatcher's log. The worktree is left
    on the reviewed commit, clean.
    """
    cfg, store = project.cfg, project.store
    if not enabled(cfg):
        return []
    bead_dir = store.bead_dir(bead.id)
    review = findings.load(bead_dir, max(bead.round, 1))
    if review is None or not review.proposed():
        return []
    require = cfg.review.require_repro == "require"
    said: list[str] = []
    proven: list[Finding] = []
    for f in review.proposed():
        if not f.repro_file:
            if require and not untestable(f):
                _demote(f, "no failing test: a finding blocks only when a test proves it")
                said.append(f"{f.id}: no test, listed")
            continue
        source = safe_path(worktree, f.repro_file)
        tracked = gitops.ok(worktree, "ls-files", "--error-unmatch", "--", f.repro_file)
        if source is None or not source.is_file() or tracked:
            f.repro = "missing"  # an existing test that failed would have failed the gate
        else:
            copy = kept(bead_dir, f)
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_text(source.read_text())
            f.repro = run_test(cfg, worktree, f.repro_file)
        if f.repro == "fails":
            proven.append(f)
        elif require:
            _demote(f, f"its test does not prove it ({_words(f.repro)})")
        said.append(f"{f.id}: test {f.repro}")
    if proven and review.head:
        _on_base(cfg, worktree, review, proven, bead_dir)
        for f in proven:
            said.append(f"{f.id}: on the base the test {f.repro_base or 'was not run'}")
            if not require:
                continue
            if f.repro_base == "passes":
                f.auto, f.ruling, f.ruling_reason = True, "blocks", BLOCKS_REASON
            elif f.repro_base == "fails":
                f.auto, f.ruling, f.ruling_reason = True, "follow_up", OLD_REASON
    findings.save(bead_dir, review)
    for f in review.findings:
        if f.repro:
            store.event(
                "repro",
                bead=bead.id,
                round=review.round,
                id=f.id,
                file=f.repro_file,
                here=f.repro,
                base=f.repro_base or None,
                ruling=f.ruling if f.auto else None,
            )
    return said


def _words(state: str) -> str:
    return {
        "passes": "it passes",
        "broken": "it could not be run",
        "missing": "the file named is not a new file: it does not exist, or it replaces a "
        "file that was already in the repository",
    }.get(state, state)


def _demote(finding: Finding, reason: str) -> None:
    finding.proposed = False
    finding.severity = "P1"
    finding.demoted = reason


def _restore(worktree: Path, commit: str) -> None:
    gitops.git(worktree, "checkout", "--quiet", "--force", "--detach", commit)
    gitops.git(worktree, "clean", "-fdq")


def _on_base(
    cfg: Config, worktree: Path, review: Review, proven: list[Finding], bead_dir: Path
) -> None:
    """Run the proving tests on the commit the change started from."""
    try:
        start = gitops.merge_base(worktree, review.base, review.head)
        _restore(worktree, start)
    except gitops.GitError:
        return
    try:
        for f in proven:
            target = safe_path(worktree, f.repro_file)
            if target is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(kept(bead_dir, f).read_text())
            f.repro_base = run_test(cfg, worktree, f.repro_file)
            target.unlink(missing_ok=True)
    finally:
        _restore(worktree, review.head)


# ---- from the second round ---------------------------------------------------------


def provable(previous: Review | None, bead_dir: Path) -> list[Finding]:
    """The confirmed findings of the last round, when every one of them has a
    kept test that failed. An empty list means a reviewer has to look."""
    if previous is None:
        return []
    blockers = previous.blocking()
    if blockers and all(f.repro == "fails" and kept(bead_dir, f).is_file() for f in blockers):
        return blockers
    return []


def rerun(cfg: Config, worktree: Path, blockers: list[Finding], bead_dir: Path) -> dict[str, str]:
    """Run forge's own copies of the tests on the new commit: finding id to
    ``passes``, ``fails``, ``broken`` or ``missing``. A copy the coder changed
    does not count: the test that proved the finding is the one that is run."""
    states: dict[str, str] = {}
    for f in blockers:
        target = safe_path(worktree, f.repro_file)
        if target is None:
            states[f.id] = "missing"
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(kept(bead_dir, f).read_text())
        states[f.id] = run_test(cfg, worktree, f.repro_file)
    return states


def still_failing(
    cfg: Config, worktree: Path, blockers: list[Finding], bead_dir: Path
) -> list[Finding]:
    """The findings whose kept test does not pass on the new commit."""
    states = rerun(cfg, worktree, blockers, bead_dir)
    return [f for f in blockers if states.get(f.id) != "passes"]
