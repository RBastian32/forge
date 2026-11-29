"""Context packs: the files a bead probably touches, and the tests that go with them.

Before a session starts, forge searches the repository for what the bead's text
mentions (paths, identifiers, words of the title) and lists the likely files in
the brief. It is a text search with a handful of git commands, so it is fast
and the same input always gives the same output. It is a starting point for the
coder, not a boundary.
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from forge.beads import Bead

MAX_BYTES = 400_000
TOO_COMMON = 25  # an identifier found in more files than this says nothing
MAX_IDENTIFIERS = 30
GIT_TIMEOUT = 20
DEFAULT_TEST_PATTERNS = ("test_*.py", "*_test.py", "tests/*", "test/*")

SKIP_NAMES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "uv.lock",
    "poetry.lock",
    "pipfile.lock",
    "cargo.lock",
    "gemfile.lock",
    "go.sum",
    "composer.lock",
}
SKIP_DIRS = (".beads/", ".forge/", ".git/")
SKIP_SUFFIXES = {
    ".lock",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".webp",
    ".ico",
    ".svg",
    ".pdf",
    ".zip",
    ".gz",
    ".tar",
    ".tgz",
    ".bin",
    ".so",
    ".dylib",
    ".o",
    ".a",
    ".pyc",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".mp3",
    ".mp4",
    ".mov",
    ".wav",
    ".stl",
    ".sqlite",
    ".db",
}
STOP_WORDS = {
    "this",
    "that",
    "with",
    "from",
    "into",
    "when",
    "then",
    "than",
    "have",
    "should",
    "must",
    "will",
    "make",
    "makes",
    "add",
    "adds",
    "fix",
    "fixes",
    "update",
    "updates",
    "support",
    "allow",
    "allows",
    "remove",
    "removes",
    "change",
    "changes",
    "implement",
    "using",
    "use",
    "uses",
    "each",
    "every",
    "some",
    "more",
    "less",
    "also",
    "only",
    "does",
    "doesn",
    "not",
    "new",
    "old",
    "bead",
    "task",
    "test",
    "tests",
    "code",
    "file",
    "files",
    "feature",
    "bug",
    "issue",
    "work",
    "give",
    "gives",
    "show",
    "shows",
    "about",
    "over",
    "after",
    "before",
    "being",
    "their",
    "there",
    "these",
    "those",
    "what",
    "which",
    "while",
    "where",
    "your",
    "they",
}

_PATH_TOKEN = re.compile(r"[A-Za-z0-9_./\\-]+")
_BACKTICKED = re.compile(r"`([^`\n]+)`")
_SNAKE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b")
_CAMEL = re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+\b")
_DOTTED = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\b")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,}")


@dataclass
class Pack:
    files: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)
    why: dict[str, str] = field(default_factory=dict)  # path -> short reason

    def __bool__(self) -> bool:
        return bool(self.files or self.tests)


def is_test(path: str, patterns: Sequence[str]) -> bool:
    """Whether ``path`` is a test file. A pattern is tried on the whole path, on
    each trailing part of it (so ``tests/*`` matches at any depth) and on the
    file name."""
    parts = path.split("/")
    for i in range(len(parts)):
        tail = "/".join(parts[i:])
        if any(fnmatch.fnmatchcase(tail, pat) for pat in patterns):
            return True
    return False


def excluded(path: str) -> bool:
    low = path.lower()
    name = low.rsplit("/", 1)[-1]
    if name in SKIP_NAMES or low.startswith(SKIP_DIRS) or any(f"/{d}" in low for d in SKIP_DIRS):
        return True
    return PurePosixPath(low).suffix in SKIP_SUFFIXES


def _git(cwd: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout if proc.returncode in (0, 1) else ""


def _tracked(cwd: Path) -> list[str]:
    raw = _git(cwd, "ls-files", "-z")
    return sorted(p for p in raw.split("\0") if p and not excluded(p))


def _grep(cwd: Path, term: str) -> list[str]:
    out = _git(cwd, "grep", "-l", "-I", "-w", "-F", "-e", term)
    return sorted(line for line in out.splitlines() if line and not excluded(line))


def _small(cwd: Path, path: str) -> bool:
    try:
        return (cwd / path).stat().st_size <= MAX_BYTES
    except OSError:
        return False


def _bead_text(bead: Bead) -> str:
    return "\n".join((bead.title, bead.description, bead.design, bead.acceptance))


def named_paths(text: str, tracked: set[str], by_name: dict[str, list[str]]) -> list[str]:
    """Tracked files the text names, in order of first mention."""
    found: list[str] = []
    for raw in _PATH_TOKEN.findall(text):
        token = raw.replace("\\", "/")
        if token.startswith("./"):
            token = token[2:]
        token = token.rstrip(".-/")  # a sentence's full stop is not part of the path
        match = ""
        if token in tracked:
            match = token
        elif "/" not in token and "." in token and len(by_name.get(token, [])) == 1:
            match = by_name[token][0]
        if match and match not in found:
            found.append(match)
    return found


def identifiers(text: str) -> list[str]:
    """Identifiers worth a search, in order of first appearance."""
    seen: dict[str, None] = {}

    def keep(word: str) -> None:
        if len(word) >= 4 and word.lower() not in STOP_WORDS:
            seen.setdefault(word, None)

    for span in _BACKTICKED.findall(text):
        if "/" in span:
            continue
        for word in _IDENT.findall(span):
            keep(word)
        for dotted in _DOTTED.findall(span):
            keep(dotted)
    for pattern in (_SNAKE, _CAMEL, _DOTTED):
        for word in pattern.findall(text):
            keep(word)
    return list(seen)[:MAX_IDENTIFIERS]


def title_words(title: str) -> list[str]:
    words: dict[str, None] = {}
    for word in _WORD.findall(title.lower()):
        if len(word) >= 4 and word not in STOP_WORDS:
            words.setdefault(word, None)
    return list(words)


def _stem_tokens(path: str) -> set[str]:
    stem = PurePosixPath(path).stem.lower()
    tokens = {t for t in re.split(r"[_\-.]+", stem) if t}
    return tokens | {t.rstrip("s") for t in tokens if t.endswith("s") and len(t) > 4}


def _related_tests(
    cwd: Path, source: str, tracked: list[str], patterns: Sequence[str]
) -> list[tuple[str, str]]:
    """Test files for one source file: by name first, then by mention of its stem."""
    pure = PurePosixPath(source)
    stem, suffix = pure.stem, pure.suffix
    if not stem or stem == "__init__" or len(stem) < 3:
        return []
    names = {f"test_{stem}{suffix}", f"{stem}_test{suffix}"}
    found: list[tuple[str, str]] = []
    for path in tracked:
        if path != source and path.rsplit("/", 1)[-1] in names and is_test(path, patterns):
            found.append((path, f"test for {pure.name}"))
    hits = _grep(cwd, stem)
    if len(hits) <= TOO_COMMON:
        for path in hits:
            if path != source and is_test(path, patterns) and all(path != f[0] for f in found):
                found.append((path, f"mentions {stem}"))
    return [(p, why) for p, why in found if _small(cwd, p)]


def build(
    cwd: Path,
    bead: Bead,
    *,
    max_files: int = 12,
    test_patterns: Sequence[str] = DEFAULT_TEST_PATTERNS,
) -> Pack:
    """The files ``bead`` probably touches, source files first, then tests."""
    text = _bead_text(bead)
    if not text.strip() or max_files <= 0:
        return Pack()
    tracked = _tracked(cwd)
    if not tracked:
        return Pack()
    tracked_set = set(tracked)
    by_name: dict[str, list[str]] = {}
    for path in tracked:
        by_name.setdefault(path.rsplit("/", 1)[-1], []).append(path)

    ranked: list[str] = []
    why: dict[str, str] = {}

    def add(path: str, reason: str) -> None:
        if path in why or not _small(cwd, path):
            return
        why[path] = reason
        ranked.append(path)

    # 1. paths named in the bead
    for path in named_paths(text, tracked_set, by_name):
        add(path, "named in the bead")

    # 2. identifiers, ranked by how many distinct ones a file holds
    hits: dict[str, list[str]] = {}
    for ident in identifiers(text):
        files = _grep(cwd, ident)
        if not files or len(files) > TOO_COMMON:
            continue
        for path in files:
            hits.setdefault(path, []).append(ident)
    for path, idents in sorted(hits.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        shown = ", ".join(f"`{i}`" for i in idents[:3])
        add(path, f"defines/uses {shown}")

    # 3. words of the title against file names
    words = title_words(bead.title)
    for word in words:
        for path in tracked:
            if word in _stem_tokens(path):
                add(path, f"file name matches `{word}`")

    sources = [p for p in ranked if not is_test(p, test_patterns)]
    tests = [p for p in ranked if is_test(p, test_patterns)]

    # related tests of the source files that are most likely
    for source in sources[:max_files]:
        for path, reason in _related_tests(cwd, source, tracked, test_patterns):
            if path not in why:
                tests.append(path)
                why[path] = reason
            elif why[path].startswith("file name matches"):
                why[path] = reason  # a named relation says more than a shared word

    n_tests = min(len(tests), max_files // 3)
    n_src = min(len(sources), max_files - n_tests)
    n_tests = min(len(tests), max_files - n_src)
    chosen_src, chosen_tests = sources[:n_src], tests[:n_tests]
    return Pack(
        files=chosen_src,
        tests=chosen_tests,
        why={p: why[p] for p in chosen_src + chosen_tests},
    )


def render(pack: Pack) -> str:
    """A section for the session brief; empty when there is nothing to say."""
    if not pack.files and not pack.tests:
        return ""
    lines = ["## Files this bead probably touches", ""]
    for path in pack.files:
        lines.append(f"- `{path}`: {pack.why.get(path, '')}".rstrip(": "))
    if pack.tests:
        lines += ["", "Related tests:", ""]
        for path in pack.tests:
            lines.append(f"- `{path}`: {pack.why.get(path, '')}".rstrip(": "))
    lines += [
        "",
        "This list is a starting point from a text search, not a boundary: "
        "change other files when the work needs it.",
    ]
    return "\n".join(lines) + "\n"
