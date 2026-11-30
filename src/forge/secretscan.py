"""A secret scan on the lines a diff adds, before a push or a merge.

Nothing here ever returns, logs or raises the matched value: a ``Hit`` says
what kind of secret it looks like and where, and that is all.
"""

from __future__ import annotations

import fnmatch
import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from forge import gitops

ALLOW_MARKER = "forge:allow-secret"


@dataclass(frozen=True)
class Hit:
    file: str
    line: int
    kind: str
    hint: str  # what was found, never the value itself


_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "private-key",
        "private key block (-----BEGIN ... PRIVATE KEY-----)",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ),
    (
        "aws-key",
        "AWS access key id (AKIA/ASIA + 16 characters)",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ),
    (
        "github-token",
        "GitHub token (ghp_/gho_/ghu_/ghs_ + 36 or more characters)",
        re.compile(r"\bgh[pous]_[A-Za-z0-9]{36,}"),
    ),
    (
        "github-token",
        "GitHub fine-grained token (github_pat_ + 22 or more characters)",
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}"),
    ),
    (
        "slack-token",
        "Slack token (xox + type + digits and letters)",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    ),
    (
        "telegram-token",
        "Telegram bot token (digits:35 characters)",
        re.compile(r"(?<![0-9A-Za-z])\d{8,10}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])"),
    ),
    (
        "anthropic-key",
        "Anthropic API key (sk-ant-... )",
        re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}"),
    ),
    (
        "openai-key",
        "OpenAI style API key (sk- + 20 or more characters)",
        re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    ),
    (
        "google-key",
        "Google API key (AIza + 35 characters)",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])"),
    ),
)

_ASSIGN = re.compile(
    r"""(?ix)
    (?:password|passwd|secret|token|api[_-]?key)s?       # a name that ends in such a word
    (?:[_-]?(?:key|token|secret|value|prod|dev|test|staging|live|\d+))*
    (?![\w-])               # tokenizer, secret_name, password_hash are other things
    ["']?\s*[:=]\s*
    (?:"(?P<d>[^"\n]*)"|'(?P<s>[^'\n]*)')
    """
)
_PLACEHOLDER = re.compile(
    r"(?i)changeme|change[_-]?me|x{4,}|\*{3,}|example|placeholder|your[_-]|<[^>]*>|\$\{|\{\{"
    r"|os\.environ|getenv|dummy|sample|redacted|fake|todo"
)


def _entropy(text: str) -> float:
    counts = Counter(text)
    n = len(text)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def _looks_secret(value: str) -> bool:
    if len(value) < 12 or " " in value or _PLACEHOLDER.search(value):
        return False
    if len(set(value)) < 6:
        return False
    # Plain words joined by dashes or slashes ("correct-horse-battery", a
    # resource path) are not what a generated secret looks like.
    if not any(c.isdigit() for c in value) and (value.islower() or value.isupper()):
        return False
    return _entropy(value) >= 3.0


def scan_lines(path: str, lines: Iterable[tuple[int, str]]) -> list[Hit]:
    """Pattern checks on added lines, given as ``(line number, text)``."""
    hits: list[Hit] = []
    for number, text in lines:
        if ALLOW_MARKER in text:
            continue
        found = False
        for kind, hint, pattern in _PATTERNS:
            if pattern.search(text):
                hits.append(Hit(path, number, kind, hint))
                found = True
                break
        if found:
            continue
        for m in _ASSIGN.finditer(text):
            value = m.group("d") if m.group("d") is not None else m.group("s")
            if _looks_secret(value):
                hits.append(
                    Hit(
                        path,
                        number,
                        "generic-secret",
                        f"a quoted literal of {len(value)} characters assigned to a "
                        "password, secret, token or key",
                    )
                )
                break
    return hits


_SECRET_FILES = (".env", ".env.*", "*.pem", "id_rsa", "id_ed25519", "*.p12", "credentials.json")
_NOT_SECRET_FILES = (".env.example", ".env.sample")


def _is_secret_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    if name in _NOT_SECRET_FILES:
        return False
    return any(fnmatch.fnmatch(name, pat) for pat in _SECRET_FILES)


def _allowed(path: str, allow: Sequence[str]) -> bool:
    return any(fnmatch.fnmatch(path, pat) for pat in allow)


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _unquote(name: str) -> str:
    """A path from a ``+++ b/...`` line (git quotes unusual names in C style)."""
    if name.startswith('"') and name.endswith('"'):
        raw = name[1:-1]
        try:
            return raw.encode("latin-1").decode("unicode_escape").encode("latin-1").decode("utf-8")
        except (UnicodeError, ValueError):
            return raw
    return name


def scan_diff(cwd: Path, base: str, ref: str = "HEAD", *, allow: Sequence[str] = ()) -> list[Hit]:
    """Scan only the lines added in ``git diff base...ref``."""
    raw = gitops.git(
        cwd, "diff", "--unified=0", "--no-color", "--no-ext-diff", "-M", f"{base}...{ref}"
    ).stdout
    hits: list[Hit] = []
    path = ""
    skip = True
    is_new = False
    number = 0
    pending: list[tuple[int, str]] = []

    def flush() -> None:
        nonlocal pending
        if path and not skip:
            hits.extend(scan_lines(path, pending))
        pending = []

    in_header = True  # between "diff --git" and the file's first hunk
    for line in raw.splitlines():
        if line.startswith("diff --git "):
            flush()
            path, skip, is_new, in_header = "", True, False, True
        elif line.startswith("@@"):
            in_header = False
            m = _HUNK.match(line)
            number = int(m.group(1)) if m else 0
        elif not in_header:
            # Inside a hunk every "+" line is content, also one whose own text
            # starts with "++ " and so looks like a file header.
            if line.startswith("+") and not skip:
                pending.append((number, line[1:]))
                number += 1
        elif line.startswith("new file mode"):
            is_new = True
        elif line.startswith("Binary files") or line.startswith("GIT binary patch"):
            skip = True
        elif line.startswith("--- "):
            continue
        elif line.startswith("+++ "):
            target = line[4:]
            if target == "/dev/null":
                continue
            path = _unquote(target.split("\t")[0])[2:]
            skip = _allowed(path, allow)
            if not skip and is_new and _is_secret_file(path):
                hits.append(
                    Hit(path, 0, "secret-file", "a file that looks like a secret store was added")
                )
                skip = True
    flush()
    return hits


def describe(hits: list[Hit]) -> str:
    """A short message for an agent or a person. It never shows a value."""
    if not hits:
        return "No secrets found in the diff."
    where = []
    for h in hits[:20]:
        spot = h.file if h.line == 0 else f"{h.file}:{h.line}"
        where.append(f"  {spot}: {h.hint}")
    more = f"\n  ... and {len(hits) - 20} more" if len(hits) > 20 else ""
    return (
        f"The diff adds {len(hits)} thing(s) that look like secrets (the values are not shown):\n"
        + "\n".join(where)
        + more
        + "\nRemove the secret from the change and from git history, and rotate it, because it "
        "must be treated as leaked. If it is a false positive, add `forge:allow-secret` on that "
        "line, or add the path to `[secrets] allow` in forge.toml."
    )
