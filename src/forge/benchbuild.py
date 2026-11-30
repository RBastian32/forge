"""Building a benchmark with an objective answer key from a project's own history.

A case is one merged ticket of a real repository, twice:

* ``bug``: the code as merged, with one planted defect on a line the ticket
  added. The defect is one the ticket's own tests catch (at least one of them
  fails) and nothing else catches (the rest of the suite still passes). The
  test files that catch it are then removed, so the visible suite passes: the
  defect is exactly the kind that would reach review.
* ``clean``: the code as merged, with the same test files removed.

A finding that describes the planted defect is true of ``bug`` and false of
``clean``; the removed tests are the proof, and nobody's opinion is involved.

Everything here is deterministic and calls no model. It works on Python
projects tested with pytest whose tickets were merged with merge commits that
name the ticket (``... [abc-12]``).
"""

from __future__ import annotations

import ast
import random
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from forge.env import clean_env

TICKET = re.compile(r"\[([a-z][a-z0-9]*-[a-z0-9.]+)\]")
FAILED = re.compile(r"^FAILED (\S+?)::", re.MULTILINE)

# One-line mutation operators: (name, pattern, replacement). Each is the kind
# of slip a coder makes: a boundary, a flipped condition, a wrong constant.
OPERATORS: tuple[tuple[str, str, str], ...] = (
    ("le-to-lt", r"<=", "<"),
    ("ge-to-gt", r">=", ">"),
    ("lt-to-le", r"(?<![<=!>])<(?![<=])", "<="),
    ("gt-to-ge", r"(?<![<=!>-])>(?![>=])", ">="),
    ("eq-to-ne", r"==", "!="),
    ("ne-to-eq", r"!=", "=="),
    ("and-to-or", r"\band\b", "or"),
    ("or-to-and", r"\bor\b", "and"),
    ("drop-not", r"\bnot\s+", ""),
    ("is-none-flip", r"\bis None\b", "is not None"),
    ("is-not-none-flip", r"\bis not None\b", "is None"),
    ("true-to-false", r"\bTrue\b", "False"),
    ("false-to-true", r"\bFalse\b", "True"),
    ("min-to-max", r"\bmin\(", "max("),
    ("max-to-min", r"\bmax\(", "min("),
    ("plus-to-minus", r"(?<=[\w)\]]) \+ (?=[\w(\[])", " - "),
    ("minus-to-plus", r"(?<=[\w)\]]) - (?=[\w(\[])", " + "),
    ("int-plus-one", r"(?<![\w.])(\d+)(?![\w.])", "__INT_PLUS_ONE__"),
)
_SKIP_LINE = re.compile(r"^\s*(#|@|import |from |def |class |\"\"\"|'''|\"|'|$)")


@dataclass
class Mutant:
    file: str
    line: int  # 1-based, in the merged file
    operator: str
    original: str
    mutated: str


@dataclass
class Case:
    id: str
    ticket: str
    title: str
    merge: str
    base: str
    mutant: Mutant
    hidden_tests: list[str]  # test files removed from both variants
    failing: list[str]  # the tests in them that fail on the bug
    spec: str = ""
    claim: dict[str, Any] = field(default_factory=dict)  # title, problem; writer

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_json(data: dict[str, Any]) -> Case:
        mutant = Mutant(**data["mutant"])
        return Case(**{**data, "mutant": mutant})


# ---- mutation -----------------------------------------------------------------


def mutate_line(text: str) -> list[tuple[str, str]]:
    """Every (operator, new line) one operator application gives for a line."""
    if _SKIP_LINE.match(text):
        return []
    code, hash_, comment = text.partition("  #")
    out: list[tuple[str, str]] = []
    for name, pattern, replacement in OPERATORS:
        match = re.search(pattern, code)
        if not match:
            continue
        if replacement == "__INT_PLUS_ONE__":
            new = code[: match.start()] + str(int(match.group(1)) + 1) + code[match.end() :]
        else:
            new = code[: match.start()] + replacement + code[match.end() :]
        if new != code:
            out.append((name, new + hash_ + comment))
    return out


def in_string(source: str, line: int) -> bool:
    """True when the 1-based ``line`` lies inside a multi-line string (a docstring)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return True
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            end = getattr(node, "end_lineno", node.lineno) or node.lineno
            if node.lineno < line <= end or (node.lineno == line and end > line):
                return True
    return False


def candidates(source: str, lines: list[int], path: str) -> list[Mutant]:
    """The mutants of ``source`` on the given 1-based lines that still parse."""
    rows = source.split("\n")
    found: list[Mutant] = []
    for number in lines:
        if not 1 <= number <= len(rows) or in_string(source, number):
            continue
        for name, new in mutate_line(rows[number - 1]):
            changed = "\n".join([*rows[: number - 1], new, *rows[number:]])
            try:
                ast.parse(changed)
            except SyntaxError:
                continue
            found.append(Mutant(path, number, name, rows[number - 1], new))
    return found


def apply(root: Path, mutant: Mutant) -> None:
    path = root / mutant.file
    rows = path.read_text().split("\n")
    if rows[mutant.line - 1] != mutant.original:
        raise ValueError(f"{mutant.file}:{mutant.line} is not the line the mutant was made from")
    rows[mutant.line - 1] = mutant.mutated
    path.write_text("\n".join(rows))


# ---- the repository -----------------------------------------------------------


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip()[:300]}")
    return proc.stdout


def is_test(path: str) -> bool:
    name = Path(path).name
    return path.endswith(".py") and (
        name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"
    )


def tickets(repo: Path) -> list[tuple[str, str, str, str]]:
    """Merged tickets, newest first: (merge commit, its first parent, ticket id, title)."""
    out = []
    for line in git(repo, "log", "--merges", "--first-parent", "--format=%H %P\t%s").splitlines():
        hashes, _, subject = line.partition("\t")
        parts = hashes.split()
        found = TICKET.search(subject)
        if len(parts) >= 2 and found:
            out.append((parts[0], parts[1], found.group(1), TICKET.sub("", subject).strip()))
    return out


def added_lines(repo: Path, base: str, merge: str) -> dict[str, list[int]]:
    """Per non-test Python file: the lines of the merged file that the ticket added."""
    lines: dict[str, list[int]] = {}
    current = ""
    for row in git(repo, "diff", "-U0", "--no-renames", base, merge, "--", "*.py").splitlines():
        if row.startswith("+++ "):
            current = row[6:] if row.startswith("+++ b/") else ""
        elif row.startswith("@@") and current and not is_test(current):
            match = re.search(r"\+(\d+)(?:,(\d+))?", row)
            if match:
                start, count = int(match.group(1)), int(match.group(2) or "1")
                lines.setdefault(current, []).extend(range(start, start + count))
    return lines


def changed_tests(repo: Path, base: str, merge: str) -> list[str]:
    names = git(repo, "diff", "--name-only", "--diff-filter=AM", base, merge).splitlines()
    return [n for n in names if is_test(n) and Path(n).name != "conftest.py"]


def pytest(root: Path, *args: str, timeout: int = 600) -> tuple[int, str]:
    """Run pytest through uv in ``root``. Returns (exit code, output); 124 on a timeout."""
    command = ["uv", "run", "--quiet", "pytest", "-q", "-p", "no:cacheprovider", *args]
    try:
        proc = subprocess.run(
            command,
            cwd=root,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            env=clean_env(),
        )
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    return proc.returncode, proc.stdout + proc.stderr


def checkout(repo: Path, target: Path, commit: str) -> None:
    """A fresh clone of ``repo`` at ``commit`` in ``target`` (no shared work tree)."""
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "clone", "--quiet", "--no-hardlinks", str(repo), str(target))
    git(target, "checkout", "--quiet", "--detach", commit)


def find_case(
    probe: Path, merge: str, base: str, ticket: str, title: str, rng: random.Random, tries: int
) -> Case | None:
    """One planted defect for a ticket, or None when no mutant fits.

    A mutant fits when at least one test in the ticket's own test files fails
    and, with those files left out, the whole suite passes.
    """
    git(probe, "checkout", "--quiet", "--detach", merge)
    git(probe, "clean", "-qfd")
    tests = changed_tests(probe, base, merge)
    lines = added_lines(probe, base, merge)
    if not tests or not lines:
        return None
    code, _ = pytest(probe)
    if code != 0:
        return None  # the merged code must pass its own suite
    pool: list[Mutant] = []
    for path, numbers in lines.items():
        file = probe / path
        if file.exists():
            pool += candidates(file.read_text(), numbers, path)
    rng.shuffle(pool)
    for mutant in pool[:tries]:
        original = (probe / mutant.file).read_text()
        try:
            apply(probe, mutant)
            code, output = pytest(probe, *tests)
            if code != 1:
                continue  # not caught (or the run broke): no proof
            hidden = sorted(set(tests) & set(FAILED.findall(output)))
            if not hidden:
                continue
            code, _ = pytest(probe, *[f"--ignore={t}" for t in hidden])
            if code != 0:
                continue  # something else notices: it would never reach review
            names = sorted(set(re.findall(r"^FAILED (\S+)", output, re.MULTILINE)))
            return Case(
                id=ticket.replace(".", "-"),
                ticket=ticket,
                title=title,
                merge=merge,
                base=base,
                mutant=mutant,
                hidden_tests=hidden,
                failing=names[:20],
            )
        finally:
            (probe / mutant.file).write_text(original)
    return None


def make_workspace(repo: Path, target: Path, case: Case, *, bug: bool) -> None:
    """The tree a model sees for one variant: the merged code, the proving test
    files removed, the defect planted or not, committed on top of the merge."""
    checkout(repo, target, case.merge)
    for test in case.hidden_tests:
        (target / test).unlink(missing_ok=True)
    if bug:
        apply(target, case.mutant)
    git(target, "add", "-A")
    git(
        target,
        "-c",
        "user.name=forge-bench",
        "-c",
        "user.email=bench@localhost",
        "commit",
        "--quiet",
        "--allow-empty",
        "-m",
        f"{case.title} [{case.ticket}]",
    )
