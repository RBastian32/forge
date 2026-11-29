"""The interactive section of CLAUDE.md and AGENTS.md."""

from __future__ import annotations

from pathlib import Path

import pytest

from forge.config import Config
from forge.setup import interactive as ix


def test_the_template_is_goal_first_and_small(cfg: Config) -> None:
    text = ix.render(cfg)
    assert len(text.encode()) < 4096
    assert text.startswith(ix.BEGIN) and text.endswith(ix.END)
    assert "{" not in text.replace("`", "")  # every placeholder is filled
    for needed in ("forge status", "forge decide", "forge plan", "forge tier", "--assignee=Ralph"):
        assert needed in text
    assert "Ralph" in text and "Alice" in text and "sam" in text


def test_the_section_names_the_github_account_in_pr_mode(cfg: Config) -> None:
    import dataclasses

    pr = dataclasses.replace(cfg, ship=dataclasses.replace(cfg.ship, github_account="octo"))
    assert "gh auth token --user octo" in ix.render(pr)


def test_a_missing_file_is_created_with_a_heading(tmp_path: Path, cfg: Config) -> None:
    path = tmp_path / "CLAUDE.md"
    assert ix.install(path, cfg) == "created"
    assert path.read_text().startswith("# Project Instructions for AI Agents\n\n" + ix.BEGIN)
    assert ix.install(path, cfg) == "unchanged"
    assert ix.is_current(path, cfg)


def test_the_section_goes_after_the_first_heading(tmp_path: Path, cfg: Config) -> None:
    path = tmp_path / "AGENTS.md"
    path.write_text("# Demo\n\nWhat it does.\n\n## Build\n\nrun it\n")
    assert ix.install(path, cfg) == "added"
    text = path.read_text()
    assert text.index("# Demo") < text.index("What it does.") < text.index(ix.BEGIN)
    assert text.index(ix.END) < text.index("## Build")
    assert "run it" in text


def test_a_heading_inside_a_code_fence_is_not_the_first_heading(
    tmp_path: Path, cfg: Config
) -> None:
    path = tmp_path / "CLAUDE.md"
    path.write_text("```\n# not a heading\n```\n\n# Real\n\nbody\n")
    ix.install(path, cfg)
    text = path.read_text()
    assert text.index("# Real") < text.index(ix.BEGIN)


def test_the_section_goes_before_the_beads_block(tmp_path: Path, cfg: Config) -> None:
    path = tmp_path / "CLAUDE.md"
    path.write_text("# Demo\n\n<!-- BEGIN BEADS INTEGRATION v:1 -->\nbeads\n<!-- END -->\n")
    ix.install(path, cfg)
    text = path.read_text()
    assert text.index("# Demo") < text.index(ix.BEGIN) < text.index("<!-- BEGIN BEADS")


def test_a_beads_heading_also_counts_as_the_beads_block(tmp_path: Path, cfg: Config) -> None:
    path = tmp_path / "CLAUDE.md"
    path.write_text("# Demo\n\nintro\n\n## Beads\n\nuse bd\n")
    ix.install(path, cfg)
    text = path.read_text()
    assert text.index(ix.END) < text.index("## Beads")


def test_a_file_without_a_heading_gets_the_section_at_the_top(tmp_path: Path, cfg: Config) -> None:
    path = tmp_path / "CLAUDE.md"
    path.write_text("just notes\n")
    ix.install(path, cfg)
    assert path.read_text().startswith(ix.BEGIN)
    assert path.read_text().rstrip().endswith("just notes")


def test_an_old_loop_block_is_replaced(tmp_path: Path, cfg: Config) -> None:
    path = tmp_path / "CLAUDE.md"
    path.write_text(f"# Demo\n\n{ix.OLD_BEGIN}\nold text\n{ix.OLD_END}\n\nafter\n")
    assert ix.install(path, cfg) == "replaced"
    text = path.read_text()
    assert "old text" not in text and ix.OLD_BEGIN not in text
    assert ix.markers_intact(text) and text.rstrip().endswith("after")


def test_a_forge_block_is_replaced_and_the_rest_kept(tmp_path: Path, cfg: Config) -> None:
    path = tmp_path / "CLAUDE.md"
    path.write_text(f"# Demo\n\nmine\n\n{ix.BEGIN}\nedited\n{ix.END}\n\nafter\n")
    assert ix.install(path, cfg) == "replaced"
    text = path.read_text()
    assert "edited" not in text and "mine" in text and text.rstrip().endswith("after")


@pytest.mark.parametrize(
    "text",
    [
        f"{ix.BEGIN}\nno end\n",
        f"{ix.END}\nthen\n{ix.BEGIN}\n",
        f"{ix.BEGIN}\n{ix.END}\n{ix.BEGIN}\n{ix.END}\n",
        f"{ix.OLD_BEGIN}\nno end\n",
    ],
)
def test_broken_markers_are_detected_and_never_rewritten(
    tmp_path: Path, cfg: Config, text: str
) -> None:
    assert not ix.markers_intact(text)
    assert ix.broken(text)
    path = tmp_path / "CLAUDE.md"
    path.write_text(text)
    with pytest.raises(ValueError, match="markers"):
        ix.install(path, cfg)
    assert path.read_text() == text


def test_markers_intact_needs_exactly_one_pair_in_order() -> None:
    assert ix.markers_intact(f"{ix.BEGIN}\nx\n{ix.END}")
    assert not ix.markers_intact("nothing")
    assert not ix.markers_intact(f"{ix.END}{ix.BEGIN}")


def test_is_current_is_false_after_an_edit_or_when_missing(tmp_path: Path, cfg: Config) -> None:
    path = tmp_path / "CLAUDE.md"
    assert not ix.is_current(path, cfg)
    ix.install(path, cfg)
    path.write_text(path.read_text().replace("Orientation", "Welcome"))
    assert not ix.is_current(path, cfg)
