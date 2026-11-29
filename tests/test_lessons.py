"""The lessons file: rules from confirmed findings that the coder reads."""

from __future__ import annotations

import argparse
import dataclasses
from pathlib import Path

import pytest

from forge import cli, lessons
from forge import config as config_mod
from forge.api import Result
from forge.config import Config
from forge.findings import Finding, Review


def finding(**kw: object) -> Finding:
    base: dict[str, object] = {
        "id": "r1-1",
        "file": "hello.txt",
        "line": 3,
        "severity": "P1",
        "title": "Greets the wrong planet",
        "problem": "p",
    }
    return Finding(**{**base, **kw})  # type: ignore[arg-type]


def test_add_writes_a_header_and_one_line(cfg: Config) -> None:
    line = lessons.add(cfg, "Check   the  empty list", bead="tst-1")
    assert line == "- Check the empty list [tst-1]"
    text = lessons.path(cfg).read_text()
    assert text.startswith("# Lessons")
    assert "edit this file by hand" in text
    assert lessons.path(cfg) == cfg.forge_dir / "lessons.md"


def test_load_returns_rules_oldest_first_without_the_dash(cfg: Config) -> None:
    lessons.add(cfg, "first")
    lessons.add(cfg, "second", bead="tst-2")
    assert lessons.load(cfg) == ["first", "second [tst-2]"]
    assert lessons.load(cfg, limit=1) == ["second [tst-2]"]
    assert lessons.load(cfg, limit=0) == []


def test_load_without_a_file_is_empty(cfg: Config) -> None:
    assert lessons.load(cfg) == []
    assert lessons.render(cfg) == ""


def test_duplicates_are_ignored_whatever_the_case_spacing_or_bead_tag(cfg: Config) -> None:
    assert lessons.add(cfg, "Check the empty list", bead="tst-1")
    assert lessons.add(cfg, "  check THE   empty list ", bead="tst-9") == ""
    assert lessons.add(cfg, "Check the empty list") == ""
    assert len(lessons.load(cfg)) == 1


def test_an_empty_rule_is_not_added(cfg: Config) -> None:
    assert lessons.add(cfg, "   ") == ""
    assert not lessons.path(cfg).exists()


def test_a_long_rule_is_cut_at_a_sentence_end(cfg: Config) -> None:
    long = ("This is a sentence that goes on. " * 12).strip()
    line = lessons.add(cfg, long)
    assert len(line) - 2 <= 240
    assert line.endswith("on.")
    unbroken = lessons.add(cfg, "x" * 500)
    assert len(unbroken) - 2 <= 241 and unbroken.endswith("…")


def test_remove_takes_a_one_based_number(cfg: Config) -> None:
    for rule in ("one", "two", "three"):
        lessons.add(cfg, rule)
    assert lessons.remove(cfg, 2) == "two"
    assert lessons.load(cfg) == ["one", "three"]
    assert lessons.remove(cfg, 0) == ""
    assert lessons.remove(cfg, 3) == ""
    assert lessons.load(cfg) == ["one", "three"]
    assert lessons.path(cfg).read_text().startswith("# Lessons")


def test_a_hand_edited_file_with_other_markdown_still_loads_its_rules(cfg: Config) -> None:
    lessons.path(cfg).parent.mkdir(parents=True, exist_ok=True)
    lessons.path(cfg).write_text(
        "# My notes\n\nSome intro text.\n\n## Rules\n- keep functions small\n"
        "  - indented rule\n-not a rule\n* other bullet\n\n- \n- last one\n"
    )
    assert lessons.load(cfg) == ["keep functions small", "indented rule", "last one"]
    assert lessons.add(cfg, "appended")
    assert lessons.load(cfg)[-1] == "appended"
    assert lessons.remove(cfg, 2) == "indented rule"
    assert "My notes" in lessons.path(cfg).read_text()


def test_add_after_a_file_without_a_final_newline(cfg: Config) -> None:
    lessons.path(cfg).parent.mkdir(parents=True, exist_ok=True)
    lessons.path(cfg).write_text("- old rule")
    lessons.add(cfg, "new rule")
    assert lessons.load(cfg) == ["old rule", "new rule"]


def test_from_finding_joins_the_title_and_the_reason_with_the_area() -> None:
    f = finding(ruling="blocks", ruling_reason="breaks acceptance 1")
    assert lessons.from_finding(f) == "Greets the wrong planet: breaks acceptance 1 (hello.txt)"


def test_from_finding_names_the_top_level_directory_and_drops_line_numbers() -> None:
    f = finding(
        file="src/forge/feed.py",
        line=42,
        title="parse_feed fails on empty input (feed.py:42).",
        ruling_reason="See lines 40-44: it raises.",
    )
    rule = lessons.from_finding(f)
    assert rule == "parse_feed fails on empty input (feed.py): See: it raises (src/)"
    assert "42" not in rule


def test_from_finding_skips_a_reason_that_adds_nothing() -> None:
    f = finding(title="Missing bounds check", ruling_reason="missing bounds check.")
    assert lessons.from_finding(f) == "Missing bounds check (hello.txt)"
    assert lessons.from_finding(finding(title="Off by one", ruling_reason="")) == (
        "Off by one (hello.txt)"
    )


def test_from_finding_uses_a_longer_reason_that_contains_the_title() -> None:
    f = finding(title="Off by one", ruling_reason="Off by one when the list is empty")
    assert lessons.from_finding(f) == "Off by one when the list is empty (hello.txt)"


def test_from_finding_without_a_file_or_title() -> None:
    assert lessons.from_finding(finding(file="", title="Leaks a handle")) == "Leaks a handle"
    assert lessons.from_finding(finding(title="  ")) == ""


def test_record_review_adds_only_blocking_findings(cfg: Config) -> None:
    review = Review(
        bead="tst-1",
        round=1,
        findings=[
            finding(id="r1-1", ruling="blocks", ruling_reason="breaks acceptance 1"),
            finding(id="r1-2", title="Naming nit", ruling="non-blocking"),
            finding(id="r1-3", title="Unjudged"),
            finding(id="r1-4", file="src/a.py", title="Drops the last item", ruling="blocks"),
        ],
    )
    added = lessons.record_review(cfg, "tst-1", review)
    assert added == [
        "- Greets the wrong planet: breaks acceptance 1 (hello.txt) [tst-1]",
        "- Drops the last item (src/) [tst-1]",
    ]
    assert len(lessons.load(cfg)) == 2
    assert lessons.record_review(cfg, "tst-2", review) == []


def test_render_shows_the_newest_rules_up_to_the_limit(cfg: Config) -> None:
    small = dataclasses.replace(cfg, lessons=dataclasses.replace(cfg.lessons, max_in_prompt=2))
    for rule in ("one", "two", "three"):
        lessons.add(small, rule)
    text = lessons.render(small)
    assert text.startswith("## Lessons from earlier reviews in this project\n")
    assert "- two\n- three\n" in text
    assert "- one" not in text
    assert "do not repeat them" in text


def run_cli(repo: Path, *argv: str, env: dict[str, str] | None = None) -> Result:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers()

    def add(name: str, handler: object, help: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help)
        p.add_argument("--json", action="store_true")
        p.add_argument("--project")
        p.add_argument("--as", dest="as_role")
        p.set_defaults(handler=handler)
        return p

    lessons.register(add)
    args = parser.parse_args(["lessons", *argv, "--project", str(repo)])
    return args.handler(args)  # type: ignore[no-any-return]


def test_cli_adds_shows_and_removes(repo: Path, cfg: Config) -> None:
    assert "No lessons yet" in run_cli(repo).message
    added = run_cli(repo, "add", "Never trust the input")
    assert added.ok and added.data["added"] == "- Never trust the input [human]"
    assert run_cli(repo, "add", "never trust the input").message == "That lesson is already there."
    shown = run_cli(repo, "show")
    assert shown.message == "1. Never trust the input [human]"
    assert shown.data["lessons"] == ["Never trust the input [human]"]
    assert run_cli(repo, "remove", "1").data["removed"] == "Never trust the input [human]"
    assert lessons.load(config_mod.load(repo / "forge.toml")) == []
    assert not run_cli(repo, "remove", "1").ok


def test_cli_needs_arguments_and_refuses_sessions(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(cli.UsageError):
        run_cli(repo, "add")
    with pytest.raises(cli.UsageError):
        run_cli(repo, "remove", "x")
    monkeypatch.setenv("FORGE_SESSION", "s-1")
    monkeypatch.setenv("FORGE_ROLE", "coder")
    with pytest.raises(cli.UsageError, match="human's command"):
        run_cli(repo, "add", "a rule")
    assert run_cli(repo, "show").ok
