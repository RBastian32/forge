"""The terminal views are framed and coloured without changing a word."""

from __future__ import annotations

import io

import pytest
from test_board import NOW, sample

from forge import board, style


def test_painting_changes_no_word_and_keeps_every_frame_the_same_width() -> None:
    width = 100
    lines = board.render_board(sample(), width - 2, now=NOW)
    painted = style.paint_board(lines, width)
    seen = "\n".join(style.plain(line) for line in painted)
    for line in lines:
        for word in line.split():
            if set(word) != {"─"}:
                assert word in seen, word
    framed = [style.plain(row) for row in painted if any(c in row for c in "│╭╰")]
    assert framed and {len(row) for row in framed} == {width}
    assert all(len(style.plain(row)) <= width for row in painted)
    # each section became a frame with its heading in the border
    for heading in ("NEEDS YOU", "BEING WORKED ON", "WAITING THEIR TURN", "DONE IN THIS RUN"):
        assert any(style.plain(row).startswith(f" ╭─ {heading} ") for row in painted), heading
    # what needs the person stands out; a quiet section does not
    needs = next(row for row in painted if "NEEDS YOU" in row)
    assert style.YELLOW in needs
    quiet = sample()
    quiet["needs"] = []
    calm = style.paint_board(board.render_board(quiet, width - 2, now=NOW), width)
    assert style.YELLOW not in next(row for row in calm if "NEEDS YOU" in row)


def test_usage_is_shown_as_bars() -> None:
    text = "\n".join(board.render_board(sample(), 98, now=NOW))
    assert "Claude  ██░░░░░░░░  20% of 5 hours   ██░░░░░░░░  17% of the week" in text
    assert "Gemini  not known" in text
    assert (
        board._bar(None) == "░" * 10 and board._bar(100) == "█" * 10 and board._bar(4) == "░" * 10
    )


def test_a_seat_is_one_frame_and_a_quote_keeps_its_colour_over_lines() -> None:
    data = {
        "seat": "review",
        "working": True,
        "running": True,
        "who": "Alice",
        "doing": "reviewing",
        "bead": "tst-5",
        "title": "The Bluetooth link",
        "since": "2026-11-30T22:54:49-0500",
        "ended": "",
        "outcome": "",
        "model": "Codex",
        "count": 2,
        "steps": [
            {"at": "2026-11-30T22:55:00-0500", "text": "Ran the tests"},
            {"at": "2026-11-30T22:56:00-0500", "text": "“" + "six tests fail " * 8 + "”"},
        ],
    }
    width = 60
    painted = style.paint_seat(board.render_seat(data, width - 2, 20, now=NOW), width)
    shown = [style.plain(row) for row in painted]
    assert shown[0].startswith(" ╭─ REVIEW · Alice ") and shown[0].endswith("● working ╮")
    assert shown[-1].startswith(" ╰") and {len(row) for row in shown} == {width}
    quoted = [row for row in painted if "six tests fail" in row]
    assert len(quoted) >= 2 and all(style.ITALIC in row for row in quoted)
    idle = style.paint_seat(
        board.render_seat({**data, "working": False}, width - 2, 20, now=NOW), width
    )
    assert style.plain(idle[0]).endswith("○ idle ╮")


def test_colour_only_on_a_real_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    assert style.wanted(Tty()) and not style.wanted(io.StringIO())
    monkeypatch.setenv("NO_COLOR", "1")
    assert not style.wanted(Tty())
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("TERM", "dumb")
    assert not style.wanted(Tty())


def test_shell_wrappers_and_short_scripts_read_as_sentences() -> None:
    def said(detail: str) -> str:
        return board.step({"type": "tool_call", "tool": "shell", "detail": detail})

    assert said("/bin/zsh -lc \"python3 - <<'PY' from pathlib import Path") == (
        "Ran a short script of its own"
    )
    assert said("/bin/zsh -lc 'git diff main -- src/a.cpp") == "Looked at what has changed (git)"
    assert said("python3 -c 'print(1)'") == "Ran a short script of its own"
