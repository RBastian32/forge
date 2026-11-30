from __future__ import annotations

from pathlib import Path

import pytest

from forge import secretscan
from forge.secretscan import Hit, describe, scan_diff, scan_lines

from conftest import commit_file, git

# Built from pieces so that this file does not itself look like it holds secrets.
GH = "gh" + "p_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
AWS = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
SLACK = "xo" + "xb-" + "1234567890-abcdefghij"
TELEGRAM = "123456789" + ":" + "AAH" + "x" * 0 + "abcdefghijklmnopqrstuvwxyz0123456"[:32]
ANTHROPIC = "sk-" + "ant-" + "api03-abcdefghijklmnop"
OPENAI = "sk-" + "abcdefghijklmnopqrstuvwx"
GOOGLE = "AI" + "za" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q"
KEY = "-----BEGIN " + "RSA PRIVATE KEY-----"
GENERIC = "Zq8vK2mXp9LrT4wB"


def kinds(text: str) -> list[str]:
    return [h.kind for h in scan_lines("f.py", [(1, text)])]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (f"x = '{GH}'", "github-token"),
        (f"export T={'github_pat_' + 'A' * 30}", "github-token"),
        (f"key {AWS}", "aws-key"),
        (f"key {'AS' + 'IA' + 'ABCDEFGHIJKLMNOP'}", "aws-key"),
        (f"t = {SLACK}", "slack-token"),
        (f"bot {TELEGRAM}", "telegram-token"),
        (f"k={ANTHROPIC}", "anthropic-key"),
        (f"k={OPENAI}", "openai-key"),
        (f"k={GOOGLE}", "google-key"),
        (KEY, "private-key"),
        (f'password = "{GENERIC}"', "generic-secret"),
        (f"api_key: '{GENERIC}'", "generic-secret"),
        (f'"token": "{GENERIC}"', "generic-secret"),
    ],
)
def test_each_pattern_is_found(text: str, kind: str) -> None:
    assert kinds(text) == [kind]


@pytest.mark.parametrize(
    "text",
    [
        "ghp_short",
        "AKIA123",
        "xoxb-",
        "12345:abc",
        "sk-short",
        "sk-learn is a library",
        "AIza123",
        "-----BEGIN PUBLIC KEY-----",
        'password = "changeme-please-now"',
        'password = "xxxxxxxxxxxxxxxx"',
        'token = "<your-token-here>"',
        'secret = "${SECRET_VALUE_FROM_ENV}"',
        'api_key = os.environ["API_KEY_NAME"]',
        'api_key = "example-api-key-value"',
        'password = "short"',
        'token = "aaaaaaaaaaaaaaaa"',
        "password = get_password()",
        'secret = "this is a sentence with spaces"',
    ],
)
def test_near_misses_are_not_found(text: str) -> None:
    assert kinds(text) == []


def test_the_allow_marker_skips_a_line() -> None:
    assert kinds(f"x = '{GH}'  # forge:allow-secret") == []


def test_hints_never_contain_the_secret() -> None:
    secrets = [GH, AWS, SLACK, TELEGRAM, ANTHROPIC, OPENAI, GOOGLE, GENERIC]
    lines = [(i, f'k = "{s}"' if s == GENERIC else f"k = {s}") for i, s in enumerate(secrets, 1)]
    hits = scan_lines("f.py", [*lines, (99, f'password = "{GENERIC}"')])
    assert len(hits) >= len(secrets)
    text = describe(hits) + "\n".join(h.hint for h in hits) + repr(hits)
    for s in secrets:
        assert s not in text


def test_line_numbers_are_kept() -> None:
    hits = scan_lines("a.py", [(3, "fine"), (7, f"x={GH}")])
    assert hits == [Hit("a.py", 7, "github-token", hits[0].hint)]


# ---- diffs ----


def branch(repo: Path) -> str:
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "work")
    return base


def test_only_added_lines_count(repo: Path) -> None:
    commit_file(repo, "old.py", f"a = 1\nk = '{GH}'\n", "old secret")
    base = branch(repo)
    commit_file(repo, "old.py", f"a = 2\nk = '{GH}'\n", "touch the file")
    assert scan_diff(repo, base) == []


def test_a_removed_secret_is_not_reported(repo: Path) -> None:
    commit_file(repo, "old.py", f"k = '{GH}'\n", "old secret")
    base = branch(repo)
    commit_file(repo, "old.py", "k = ''\n", "remove it")
    assert scan_diff(repo, base) == []


def test_an_added_secret_is_found_with_its_line_number(repo: Path) -> None:
    base = branch(repo)
    commit_file(repo, "src/app.py", f"import os\n\nTOKEN = '{GH}'\n")
    hits = scan_diff(repo, base)
    assert [(h.file, h.line, h.kind) for h in hits] == [("src/app.py", 3, "github-token")]
    assert GH not in describe(hits)


def test_line_numbers_after_a_hunk_in_the_middle(repo: Path) -> None:
    commit_file(repo, "a.txt", "1\n2\n3\n4\n5\n", "five lines")
    base = branch(repo)
    commit_file(repo, "a.txt", f"1\n2\nx = {AWS}\n3\n4\n5\ny = {GH}\n")
    assert [(h.line, h.kind) for h in scan_diff(repo, base)] == [
        (3, "aws-key"),
        (7, "github-token"),
    ]


def test_allow_globs_skip_files(repo: Path) -> None:
    base = branch(repo)
    commit_file(repo, "tests/data/keys.txt", f"{GH}\n")
    assert len(scan_diff(repo, base)) == 1
    assert scan_diff(repo, base, allow=["tests/*"]) == []
    assert scan_diff(repo, base, allow=["*.md"]) != []


def test_the_allow_marker_works_in_a_diff(repo: Path) -> None:
    base = branch(repo)
    commit_file(repo, "a.py", f"x = '{GH}'  # forge:allow-secret\n")
    assert scan_diff(repo, base) == []


def test_binary_files_are_skipped(repo: Path) -> None:
    base = branch(repo)
    (repo / "blob.bin").write_bytes(b"\x00\x01" + GH.encode() + b"\x00")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "binary")
    assert scan_diff(repo, base) == []


def test_an_added_env_file_is_a_secret_file(repo: Path) -> None:
    base = branch(repo)
    commit_file(repo, ".env", "NAME=value\n")
    hits = scan_diff(repo, base)
    assert [(h.file, h.line, h.kind) for h in hits] == [(".env", 0, "secret-file")]


@pytest.mark.parametrize(
    "name", [".env.local", "keys/server.pem", "id_rsa", "id_ed25519", "a.p12", "credentials.json"]
)
def test_other_secret_stores_are_found(repo: Path, name: str) -> None:
    base = branch(repo)
    commit_file(repo, name, "data\n")
    assert [h.kind for h in scan_diff(repo, base)] == ["secret-file"]


@pytest.mark.parametrize("name", [".env.example", ".env.sample", "environment.py"])
def test_example_env_files_are_fine(repo: Path, name: str) -> None:
    base = branch(repo)
    commit_file(repo, name, "NAME=value\n")
    assert scan_diff(repo, base) == []


def test_a_secret_store_that_already_existed_is_not_a_new_file(repo: Path) -> None:
    commit_file(repo, ".env", "A=1\n", "old")
    base = branch(repo)
    commit_file(repo, ".env", "A=2\n")
    assert scan_diff(repo, base) == []


def test_file_names_with_spaces(repo: Path) -> None:
    base = branch(repo)
    commit_file(repo, "my notes/a file.py", f"x = '{GH}'\n")
    assert [h.file for h in scan_diff(repo, base)] == ["my notes/a file.py"]


def test_describe_says_what_to_do() -> None:
    text = describe([Hit("a.py", 3, "github-token", "GitHub token (ghp_… 40 characters)")])
    assert "a.py:3" in text
    assert "not shown" in text
    assert "rotate" in text
    assert "forge:allow-secret" in text
    assert "[secrets] allow" in text
    assert "No secrets" in describe([])


def test_module_exports() -> None:
    assert secretscan.ALLOW_MARKER == "forge:allow-secret"


def test_an_added_line_that_looks_like_a_file_header_hides_nothing(repo: Path) -> None:
    """Inside a hunk `+++ x` is content (its text starts with `++ `), not the
    header of a new file; what follows must still be scanned."""
    base = branch(repo)
    commit_file(repo, "notes.md", f"title\n++ a list item\n{GH}\n++ {GH}\n-- not a header\n")
    hits = scan_diff(repo, base)
    assert [(h.file, h.line, h.kind) for h in hits] == [
        ("notes.md", 3, "github-token"),
        ("notes.md", 4, "github-token"),
    ]


@pytest.mark.parametrize(
    "text",
    [
        'tokenizer = "bert-base-uncased-vocab-v2"',
        'secret_name = "projects/x/secrets/api-key-1/versions/3"',
        'secret_santa = "alice-bob-carol-dave"',
        'password_hash = "$2b$12$KIXQJ8z1ZpQ0uH3nUO5Y3e"',
        'password = "correct-horse-battery"',
        'token_type = "bearer-with-refresh-1"',
        'PASSWORD = "PLEASE-SET-THIS-VALUE"',
    ],
)
def test_ordinary_code_is_not_a_secret(text: str) -> None:
    assert kinds(text) == []


@pytest.mark.parametrize(
    "text",
    [
        'password = "c0rrect-h0rse-Battery"',
        'api_key_prod: "9f8e7d6c5b4a39281706f5e4"',
        'client_secret = "aB3dE5gH7jK9mN1pQ3sT"',
        "db_passwords = 'Xy7-qqP2-LmN4-zz81'",
        'SECRET_KEY = "k3y-Zm9vYmFyYmF6cXV4"',
    ],
)
def test_generated_looking_values_under_a_secret_name_are_found(text: str) -> None:
    assert kinds(text) == ["generic-secret"]
