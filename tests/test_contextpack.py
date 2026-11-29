"""Context packs: which files a bead probably touches, found with git only."""

from __future__ import annotations

from pathlib import Path

import pytest

from forge import contextpack
from forge.beads import Bead
from forge.contextpack import Pack, build, render

from conftest import git


def put(root: Path, name: str, text: str = "x = 1\n") -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)


@pytest.fixture
def project_repo(repo: Path) -> Path:
    put(repo, "src/slug.py", "def make_slug(title):\n    return title.lower()\n")
    put(repo, "src/feed.py", "def parse_feed(text):\n    return text.split()\n")
    put(
        repo,
        "src/render.py",
        "from slug import make_slug\n\ndef draw():\n    return make_slug('a')\n",
    )
    put(repo, "src/util.py", "def helper_thing():\n    return 1\n")
    put(repo, "tests/test_slug.py", "def test_it():\n    assert True\n")
    put(repo, "tests/feed_checks.py", "from feed import parse_feed\n")
    put(repo, "tests/test_render_extra.py", "import render\n")
    put(repo, "uv.lock", "make_slug parse_feed\n")
    put(repo, "logo.png", "make_slug\n")
    put(repo, ".beads/notes.md", "make_slug\n")
    put(repo, ".forge/lessons.md", "make_slug\n")
    git(repo, "add", "-f", "-A")
    git(repo, "commit", "-q", "-m", "project")
    return repo


def bead(**kw: str) -> Bead:
    return Bead(id="tst-1", **kw)


def test_a_path_named_in_the_bead_is_listed_first(project_repo: Path) -> None:
    pack = build(project_repo, bead(title="Tidy", description="Look at src/util.py:12."))
    assert pack.files[0] == "src/util.py"
    assert pack.why["src/util.py"] == "named in the bead"


def test_a_path_in_backticks_and_a_bare_file_name_count(project_repo: Path) -> None:
    pack = build(project_repo, bead(title="Tidy", description="Edit `src/feed.py` and slug.py."))
    assert pack.files[:2] == ["src/feed.py", "src/slug.py"]


def test_a_directory_alone_counts_for_nothing(project_repo: Path) -> None:
    assert build(project_repo, bead(title="Tidy", description="Work in src/ please.")) == Pack()


def test_an_identifier_is_found_with_grep(project_repo: Path) -> None:
    pack = build(project_repo, bead(title="Tidy", description="Make `parse_feed` faster."))
    assert "src/feed.py" in pack.files
    assert pack.why["src/feed.py"] == "defines/uses `parse_feed`"


def test_files_with_more_distinct_identifiers_rank_higher(project_repo: Path) -> None:
    text = "Use `make_slug` in `draw` and also `parse_feed`."
    pack = build(project_repo, bead(title="Tidy", description=text))
    assert pack.files == ["src/render.py", "src/feed.py", "src/slug.py"]


def test_a_title_word_matches_a_file_name(project_repo: Path) -> None:
    pack = build(project_repo, bead(title="Slug generation drops accents"))
    assert pack.files == ["src/slug.py"]
    assert pack.why["src/slug.py"] == "file name matches `slug`"


def test_tests_are_found_by_name(project_repo: Path) -> None:
    pack = build(project_repo, bead(title="Slug generation drops accents"))
    assert "tests/test_slug.py" in pack.tests
    assert pack.why["tests/test_slug.py"] == "test for slug.py"


def test_tests_are_found_by_mention_of_the_module(project_repo: Path) -> None:
    pack = build(project_repo, bead(title="Tidy", description="Change src/render.py now."))
    assert pack.tests == ["tests/test_render_extra.py"]
    assert pack.why["tests/test_render_extra.py"] == "mentions render"


def test_a_too_common_identifier_is_ignored(repo: Path) -> None:
    for i in range(30):
        put(repo, f"pkg/m{i}.py", "def common_name():\n    pass\n")
    put(repo, "pkg/rare.py", "def rare_name():\n    pass\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "many")
    pack = build(repo, bead(title="Tidy", description="`common_name` and `rare_name`"))
    assert pack.files == ["pkg/rare.py"]


def test_lock_files_images_and_tool_folders_are_excluded(project_repo: Path) -> None:
    pack = build(project_repo, bead(title="Tidy", description="`make_slug` in uv.lock logo.png"))
    listed = pack.files + pack.tests
    assert listed
    assert not any(p in listed for p in ("uv.lock", "logo.png", ".beads/notes.md"))
    assert not any(p.startswith(".forge/") for p in listed)


def test_max_files_is_respected_and_source_files_come_first(project_repo: Path) -> None:
    text = "Files: src/slug.py src/feed.py src/render.py src/util.py"
    pack = build(project_repo, bead(title="Tidy", description=text), max_files=4)
    assert len(pack.files) + len(pack.tests) <= 4
    assert len(pack.files) >= len(pack.tests)
    assert pack.files[0] == "src/slug.py"
    small = build(project_repo, bead(title="Tidy", description=text), max_files=2)
    assert small.files == ["src/slug.py", "src/feed.py"]
    assert small.tests == []


def test_a_test_file_named_in_the_bead_goes_with_the_tests(project_repo: Path) -> None:
    pack = build(project_repo, bead(title="Tidy", description="See tests/feed_checks.py"))
    assert pack.files == [] and pack.tests == ["tests/feed_checks.py"]


def test_an_empty_bead_gives_an_empty_pack_and_no_section(project_repo: Path) -> None:
    pack = build(project_repo, bead(title=""))
    assert pack == Pack([], [], {})
    assert render(pack) == ""


def test_a_directory_that_is_not_a_repository_gives_an_empty_pack(tmp_path: Path) -> None:
    assert build(tmp_path, bead(title="Slug generation")) == Pack()


def test_the_same_input_gives_the_same_output(project_repo: Path) -> None:
    b = bead(title="Slug generation", description="`parse_feed`, src/util.py")
    first = build(project_repo, b)
    assert build(project_repo, b) == first
    assert render(first) == render(build(project_repo, b))


def test_render_lists_files_reasons_tests_and_a_closing_sentence(project_repo: Path) -> None:
    text = render(build(project_repo, bead(title="Slug generation drops accents")))
    assert text.startswith("## Files this bead probably touches\n")
    assert "- `src/slug.py`: file name matches `slug`" in text
    assert "- `tests/test_slug.py`: test for slug.py" in text
    assert "starting point from a text search, not a boundary" in text


def test_a_large_file_is_never_listed(repo: Path) -> None:
    put(repo, "big_slug.py", "x = 1\n" + "# pad\n" * 100_000)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "big")
    assert build(repo, bead(title="Slug", description="big_slug.py")) == Pack()


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/test_a.py", True),
        ("pkg/tests/helpers.py", True),
        ("pkg/test_b.py", True),
        ("pkg/b_test.py", True),
        ("src/slug.py", False),
        ("src/contest.py", False),
    ],
)
def test_is_test_matches_patterns_at_any_depth(path: str, expected: bool) -> None:
    assert contextpack.is_test(path, ("test_*.py", "*_test.py", "tests/*", "test/*")) is expected
