"""docs/PARITY.md must stay a complete, checkable map from loop-engineering to
forge: no row without a forge equivalent and a proof, no proof that names
something that does not exist, and nothing of the old loop left out."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from forge import cli

DOCS = Path(__file__).resolve().parents[1] / "docs"
PARITY = (DOCS / "PARITY.md").read_text()
TESTS = Path(__file__).parent

LOOP_SWITCHES = (
    "LOOP_CONFIG_FILE",
    "LOOP_EFFORT",
    "LOOP_ENGINE",
    "LOOP_KEEP_AWAKE",
    "LOOP_LOG_DIR",
    "LOOP_MODEL",
    "LOOP_OVERLAY",
    "LOOP_PRINT_PROMPT",
    "LOOP_SESSION_TIMEOUT",
    "LOOP_SHOW_BEAD",
    "LOOP_STREAM_LOG",
)
SWAP_COMMANDS = (
    "swap.py status",
    "swap.py menu",
    "swap.py set",
    "swap.py stop",
    "swap.py auto",
    "set --coder",
    "set --reviewer",
    "swap.py set --dry-run",
    "swap.py menu --dry-run",
    "swap.py --file",
    "auto --once",
    "auto --dry-run",
    "auto --interval",
    "auto --threshold",
    "--weekly-threshold",
    "auto --engines",
    "--coder-order",
    "--reviewer-order",
)
WATCH_FLAGS = ("--tui", "--replay", "--file", "--from-start", "--prefix", "--agent", "--summary")
CONFIG_COMMANDS = ("config.py check", "config.py get", "config.py export", "config.py roles")
OLD_TESTS = (
    "_layout_helpers.py",
    "test_acceptance_evidence.py",
    "test_bead_scope.py",
    "test_bootstrap_dot_loop.py",
    "test_bootstrap_engines.py",
    "test_bootstrap_interactive.py",
    "test_bootstrap_prefix.py",
    "test_config.py",
    "test_harness_drift.py",
    "test_layout_beads_pane.py",
    "test_layout_engines.py",
    "test_layout_panes.py",
    "test_layout_queue_panes.py",
    "test_layout_watchers.py",
    "test_notify.py",
    "test_pr_markdown.py",
    "test_queue.py",
    "test_queue_docs.py",
    "test_remote_allow_list.py",
    "test_reply.py",
    "test_reply_docs.py",
    "test_review_method.py",
    "test_routing_state.py",
    "test_run_agy.py",
    "test_run_busy_primary.py",
    "test_run_disallowed_tools.py",
    "test_run_fw.py",
    "test_run_github_account.py",
    "test_run_notify.py",
    "test_run_pause.py",
    "test_run_prefix.py",
    "test_run_startup_block.py",
    "test_run_watchdog.py",
    "test_swap.py",
    "test_update.py",
    "test_watch.py",
    "test_watch_tui.py",
)


def rows() -> list[tuple[str, str, str]]:
    found = []
    for line in PARITY.splitlines():
        if not line.startswith("|") or set(line) <= set("|- "):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if cells[0] == "loop-engineering":
            continue
        assert len(cells) == 3, f"a row needs three columns: {line}"
        found.append((cells[0], cells[1], cells[2]))
    return found


def commands() -> set[str]:
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.dest == "command")
    return set(sub.choices)


def test_the_table_is_substantial() -> None:
    assert len(rows()) > 150


def test_every_row_has_a_forge_equivalent_and_a_proof() -> None:
    for old, new, proof in rows():
        assert old, "a row without the loop-engineering feature"
        assert len(new) > 10 and new not in ("The same", "Ported", "Kept"), (
            f"no forge equivalent spelled out for: {old}"
        )
        assert proof, f"no proof for: {old}"


def test_every_proof_names_a_test_file_a_command_or_the_questions() -> None:
    known = commands()
    for old, _new, proof in rows():
        files = re.findall(r"`(tests/[\w./]+\.py)`", proof)
        cmds = re.findall(r"`forge ([a-z]+)", proof)
        docs = re.findall(r"`(docs/[\w./]+\.md)`", proof)
        assert files or cmds or docs, f"the proof for '{old}' names nothing checkable: {proof}"
        for name in files:
            assert (TESTS.parent / name).is_file(), f"{name} (proof for '{old}') does not exist"
        for name in cmds:
            assert name in known, f"`forge {name}` (proof for '{old}') is not a command"
        for name in docs:
            assert (DOCS.parent / name).is_file(), f"{name} (proof for '{old}') does not exist"


def test_every_forge_command_named_in_the_table_exists() -> None:
    known = commands()
    for _old, new, _proof in rows():
        for name in re.findall(r"`forge ([a-z]+)", new):
            assert name in known, f"`forge {name}` is named in PARITY.md but is not a command"


def test_what_is_not_kept_is_explained_and_asked() -> None:
    questions = (DOCS / "QUESTIONS.md").read_text()
    dropped = [(old, new, proof) for old, new, proof in rows() if "Not kept" in new]
    assert 1 <= len(dropped) <= 3, "the list of abilities that are not kept changed; review it"
    for old, new, proof in dropped:
        match = re.search(r"QUESTIONS\.md, question (\d+)", new)
        assert match, f"'{old}' is not kept but points to no question"
        assert f"## {match.group(1)}. " in questions, f"question {match.group(1)} is missing"
        assert "docs/QUESTIONS.md" in proof
        assert len(new) > 60, f"'{old}' is not kept without a reason"


@pytest.mark.parametrize(
    "names",
    [LOOP_SWITCHES, SWAP_COMMANDS, WATCH_FLAGS, CONFIG_COMMANDS, OLD_TESTS],
    ids=[
        "run.sh switches",
        "swap.py commands",
        "watch.py flags",
        "config.py commands",
        "old test files",
    ],
)
def test_nothing_of_the_old_loop_is_left_out(names: tuple[str, ...]) -> None:
    old_column = "\n".join(old for old, _new, _proof in rows())
    missing = [name for name in names if name not in old_column]
    assert not missing, f"PARITY.md does not cover: {missing}"


def test_the_settings_the_table_names_are_real(tmp_path: Path) -> None:
    """Every `[section] key` and `[section]` the table gives as an equivalent
    must exist in the configuration schema."""
    import dataclasses

    from forge import config as config_mod

    cfg = config_mod.from_dict(
        {"project": {"bead_prefix": "tst", "human": "sam"}, "ship": {"mode": "local"}},
        tmp_path / "demo",
    )
    data = dataclasses.asdict(cfg)
    for _old, new, _proof in rows():
        for section, key in re.findall(r"`\[([a-z_.<>]+)\](?: ([a-z_]+))?", new):
            if "<" in section:
                continue  # a pattern such as [routing.<tier>.<role>]
            node = data
            for part in section.split("."):
                assert isinstance(node, dict) and part in node, f"[{section}] is not a section"
                node = node[part]
            if key:
                assert key in node, f"[{section}] has no key {key}"
