"""Git helpers. Every function takes the directory to run in."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

# Paths whose changes never count as "the checkout is dirty".
IGNORED_DIRS = (".beads/", ".forge/")


class GitError(Exception):
    def __init__(self, args: Sequence[str], proc: subprocess.CompletedProcess[str]) -> None:
        self.cmd = list(args)
        self.returncode = proc.returncode
        self.output = (proc.stderr or proc.stdout or "").strip()
        super().__init__(f"git {' '.join(args)} failed ({proc.returncode}): {self.output}")


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    if check and proc.returncode != 0:
        raise GitError(args, proc)
    return proc


def out(cwd: Path, *args: str) -> str:
    return git(cwd, *args).stdout.strip()


def ok(cwd: Path, *args: str) -> bool:
    return git(cwd, *args, check=False).returncode == 0


def is_repo(cwd: Path) -> bool:
    return cwd.is_dir() and ok(cwd, "rev-parse", "--git-dir")


def toplevel(cwd: Path) -> Path:
    return Path(out(cwd, "rev-parse", "--show-toplevel")).resolve()


def common_dir(cwd: Path) -> Path:
    """The shared ``.git`` directory of this checkout and all its worktrees."""
    return Path(out(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()


def is_primary(cwd: Path) -> bool:
    """True in the main checkout, false in a linked worktree."""
    return toplevel(cwd) == common_dir(cwd).parent


def current_branch(cwd: Path) -> str:
    """The branch name, or ``HEAD`` when detached."""
    return out(cwd, "rev-parse", "--abbrev-ref", "HEAD")


def head(cwd: Path, ref: str = "HEAD") -> str:
    return out(cwd, "rev-parse", ref)


def short(cwd: Path, ref: str = "HEAD") -> str:
    return out(cwd, "rev-parse", "--short", ref)


def branch_exists(cwd: Path, branch: str) -> bool:
    return ok(cwd, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")


def dirty_files(cwd: Path, *, untracked: bool = False) -> list[str]:
    """Modified or staged tracked files, ignoring ``.beads/`` and ``.forge/``."""
    mode = "--untracked-files=all" if untracked else "--untracked-files=no"
    lines = git(cwd, "status", "--porcelain", mode).stdout.splitlines()
    files = [line[3:].strip().strip('"') for line in lines if len(line) > 3]
    return [f for f in files if not f.startswith(IGNORED_DIRS)]


def commits_ahead(cwd: Path, base: str, ref: str = "HEAD") -> int:
    return int(out(cwd, "rev-list", "--count", f"{base}..{ref}"))


def merge_base(cwd: Path, a: str, b: str) -> str:
    return out(cwd, "merge-base", a, b)


def is_ancestor(cwd: Path, ancestor: str, ref: str) -> bool:
    return ok(cwd, "merge-base", "--is-ancestor", ancestor, ref)


def slugify(title: str, limit: int = 32) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:limit].rstrip("-") or "work"


def branch_name(bead_id: str, title: str) -> str:
    """``feat/<slug>-<id>``, the naming loop-engineering used."""
    return f"feat/{slugify(title)}-{bead_id}"


def find_branch(cwd: Path, bead_id: str) -> str | None:
    """An existing ``feat/*-<id>`` branch for this bead, if any."""
    names = out(cwd, "for-each-ref", "--format=%(refname:short)", "refs/heads/feat/").split()
    for name in names:
        if name.endswith(f"-{bead_id}"):
            return name
    return None


# ---- worktrees --------------------------------------------------------------


@dataclass(frozen=True)
class Worktree:
    path: Path
    branch: str  # "" when detached
    head: str


def worktrees(cwd: Path) -> list[Worktree]:
    result: list[Worktree] = []
    path, branch, sha = None, "", ""
    for line in git(cwd, "worktree", "list", "--porcelain").stdout.splitlines() + [""]:
        if line.startswith("worktree "):
            path = Path(line[9:]).resolve()
        elif line.startswith("HEAD "):
            sha = line[5:]
        elif line.startswith("branch "):
            branch = line[7:].removeprefix("refs/heads/")
        elif not line and path is not None:
            result.append(Worktree(path, branch, sha))
            path, branch, sha = None, "", ""
    return result


def ensure_worktree(primary: Path, path: Path, ref: str) -> bool:
    """Make sure a detached worktree exists at ``path``. True when created."""
    path = path.resolve()
    if any(w.path == path for w in worktrees(primary)):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    git(primary, "worktree", "add", "--detach", str(path), ref)
    return True


def checkout_detached(cwd: Path, ref: str) -> None:
    git(cwd, "checkout", "--quiet", "--detach", ref)


def checkout_branch(cwd: Path, branch: str, *, create_from: str | None = None) -> None:
    if create_from is not None and not branch_exists(cwd, branch):
        git(cwd, "checkout", "--quiet", "-b", branch, create_from)
    else:
        git(cwd, "checkout", "--quiet", branch)


# ---- diffs ------------------------------------------------------------------


def changed_files(cwd: Path, base: str, ref: str = "HEAD") -> list[str]:
    text = out(cwd, "diff", "--name-only", f"{base}...{ref}")
    return [line for line in text.splitlines() if line]


def diff_stat(cwd: Path, base: str, ref: str = "HEAD") -> str:
    return out(cwd, "diff", "--stat", f"{base}...{ref}")


def diff_size(cwd: Path, base: str, ref: str = "HEAD") -> tuple[int, int]:
    """(files, changed lines) of ``base...ref``."""
    files = lines = 0
    for row in out(cwd, "diff", "--numstat", f"{base}...{ref}").splitlines():
        parts = row.split("\t")
        if len(parts) == 3:
            files += 1
            lines += sum(int(p) for p in parts[:2] if p.isdigit())
    return files, lines


def patch_id(cwd: Path, base: str, ref: str = "HEAD") -> str:
    """A hash of what the diff ``base...ref`` changes, wherever it sits.

    Only the changed lines count (no context, no line numbers, no blob ids),
    so the same change rebased onto a newer base hashes the same. Whitespace
    is kept: `git patch-id` drops it, and an indentation change can move a
    statement into another block.
    """
    import hashlib

    diff = git(cwd, "diff", "--unified=0", "--no-color", f"{base}...{ref}").stdout
    if not diff.strip():
        return ""
    digest = hashlib.sha256()
    for line in diff.splitlines():
        if line.startswith(("index ", "@@")):
            continue
        digest.update(line.encode("utf-8", "surrogateescape") + b"\n")
    return digest.hexdigest()


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def changed_lines(cwd: Path, base: str, ref: str = "HEAD") -> dict[str, list[tuple[int, int]]]:
    """For each file changed between two commits, the new-side line ranges."""
    ranges: dict[str, list[tuple[int, int]]] = {}
    current = ""
    for line in git(cwd, "diff", "--unified=0", base, ref).stdout.splitlines():
        if line.startswith("+++ "):
            current = line[4:].removeprefix("b/")
        elif (m := _HUNK.match(line)) and current and current != "/dev/null":
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) is not None else 1
            ranges.setdefault(current, []).append((start, start + max(count, 1) - 1))
    return ranges


def hunks_near(cwd: Path, base: str, ref: str, path: str, line: int, *, context: int = 12) -> str:
    """The diff hunks of ``path`` that touch lines near ``line`` (all of the
    file's hunks when ``line`` is 0 or nothing is near)."""
    text = git(cwd, "diff", f"--unified={context}", f"{base}...{ref}", "--", path).stdout
    if not text.strip():
        return ""
    header: list[str] = []
    hunks: list[tuple[int, int, list[str]]] = []
    for row in text.splitlines():
        m = _HUNK.match(row)
        if m:
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) is not None else 1
            hunks.append((start, start + count, [row]))
        elif hunks:
            hunks[-1][2].append(row)
        else:
            header.append(row)
    near = [h for h in hunks if line and h[0] - context <= line <= h[1] + context]
    chosen = near or hunks
    return "\n".join(header + [row for h in chosen for row in h[2]])


def _worker_marker(path: Path) -> Path:
    # A linked checkout's private Git directory survives branch changes and
    # git clean, but disappears with git worktree remove.
    return Path(out(path, "rev-parse", "--absolute-git-dir")) / "forge-worker"


def mark_worker(path: Path) -> None:
    _worker_marker(path).write_text(str(path.resolve()))


def owns_worker(primary: Path, path: Path) -> bool:
    if path.is_symlink() or not path.is_dir():
        return False
    try:
        marker = _worker_marker(path)
        return (
            not marker.is_symlink()
            and marker.read_text() == str(path.resolve())
            and toplevel(path) == path.resolve()
            and common_dir(path) == common_dir(primary)
            and not is_primary(path)
        )
    except (GitError, OSError, UnicodeError):
        return False
