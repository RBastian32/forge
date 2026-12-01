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


def test_nothing_is_cut_off_or_drawn_past_the_frame_in_a_narrow_pane() -> None:
    # Found by the person on a real run, in a pane 71 columns wide: the long
    # "Not urgent" line lost its end at the edge of the box, and the frames
    # were drawn into the pane's last column, which terminals wrap.
    data = {**sample(), "later": {"follow-up": 1, "merged": 41}}
    for width in (48, 60, 71, 84, 100):
        plain_lines = board.render_board(data, width - 2, now=NOW)
        assert all(len(row) <= width - 2 for row in plain_lines), width
        text = " ".join(" ".join(plain_lines).split())
        # every sentence is whole: wrapped, never cut
        assert "41 merged task(s) to look over (forge inbox)." in text, width
        assert "(est., every project)" in text, width
        assert "of the week" in text and "Lead answers questions" in text, width
        painted = [style.plain(row) for row in style.paint_board(plain_lines, width)]
        assert all(len(row) <= width for row in painted), width
        framed = [row for row in painted if any(c in row for c in "│╭╰")]
        assert {len(row) for row in framed} == {width}, width
        shown = " ".join(" ".join(painted).replace("│", " ").split())
        assert "41 merged task(s) to look over (forge inbox)." in shown, width


def test_a_view_leaves_the_last_column_of_the_pane_free(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import os
    import shutil

    monkeypatch.setattr(shutil, "get_terminal_size", lambda *_a, **_k: os.terminal_size((71, 42)))
    monkeypatch.setattr(style, "wanted", lambda *_a: True)
    lines = board.render_board(sample(), 60, now=NOW)
    assert board._loop(lambda w, h: lines if w >= 60 else [], style.paint_board, False, 1).ok
    drawn = [style.plain(row) for row in capsys.readouterr().out.splitlines()]
    assert drawn and max(len(row) for row in drawn) == 70  # 71 columns: the last stays free


def test_a_seat_wraps_what_does_not_fit() -> None:
    data = {
        "seat": "coder-1", "working": True, "running": True, "who": "Ralph", "doing": "coding",
        "bead": "tst-5", "title": "The Bluetooth link to the phone", "ended": "", "outcome": "",
        "since": "2026-11-30T22:54:49-0500", "model": "Claude Opus", "count": 37, "steps": [],
    }  # fmt: skip
    for width in (40, 44, 60):
        rows = board.render_seat(data, width - 2, 20, now=NOW)
        assert all(len(row) <= width - 2 for row in rows), width
        assert "37 steps" in " ".join(" ".join(rows).split()), width


def test_a_watching_view_leaves_no_old_drawing_behind(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Found by the person: a broken copy of a box stayed above the new one.
    # The first drawing was made in a wide pane; the pane was then split, the
    # terminal re-wrapped that drawing into its scroll-back, and clearing the
    # visible screen left it there. A watching view now draws on the
    # terminal's own full-screen buffer, which keeps no scroll-back, and
    # never writes more lines than the pane has.
    import os
    import shutil

    sizes = iter([(140, 42), (71, 42), (71, 12)])
    current = {"size": (140, 42)}

    def size(*_a: object, **_k: object) -> os.terminal_size:
        current["size"] = next(sizes, current["size"])
        return os.terminal_size(current["size"])

    monkeypatch.setattr(shutil, "get_terminal_size", size)
    monkeypatch.setattr(style, "wanted", lambda *_a: True)
    monkeypatch.setattr(board.sys.stdout, "isatty", lambda: True, raising=False)
    ticks = {"n": 0}

    def sleep(_seconds: float) -> None:
        ticks["n"] += 1
        if ticks["n"] >= 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(board.time, "sleep", sleep)
    data = sample()
    result = board._loop(
        lambda w, h: board.render_board(data, w, now=NOW, height=h), style.paint_board, True, 1, 8
    )
    assert result.ok
    out = capsys.readouterr().out
    assert out.startswith("\x1b[?1049h")  # the full-screen buffer, entered once
    assert out.count("\x1b[?1049h") == 1 and out.rstrip().endswith("\x1b[?1049l")  # and left
    assert "\x1b[2J" not in out  # never "clear the visible screen": that keeps scroll-back
    frames = out.split("\x1b[H")[1:]
    assert len(frames) == 3  # one per size the pane had
    for frame, (cols, rows) in zip(frames, [(140, 42), (71, 42), (71, 12)], strict=True):
        body = frame.split("\x1b[J")[0]
        drawn = [style.plain(row) for row in body.split("\n")]
        assert len(drawn) <= rows - 1, (len(drawn), rows)  # never scrolls the pane
        assert max(len(row) for row in drawn) <= cols - 1
        assert not body.endswith("\n")  # a newline on the last row would scroll
        assert "\x1b[J" in frame  # what was below the new drawing is erased
    assert style.plain(frames[2].split("\x1b[J")[0]).splitlines()[0].startswith(" FORGE  demo")


DECIDED = [
    {
        "ts": "2026-11-30T22:57:05-0500",
        "bead": "bp-358",
        "title": "core: the phone on the screen, and the pairing page",
        "kind": "question",
        "asked": "Parked by Tess: bp-358 says the home page's security panel shows the phone "
        "label, but the home page has no security panel. Where should the label go?",
        "decision": "pick",
        "text": "Add a SECURITY panel as a full-width strip at the bottom of Home.",
        "reason": "behaviour.md lists the security state as a Home panel.",
    },
    {
        "ts": "2026-11-30T23:13:32-0500",
        "bead": "bp-9x0",
        "title": "src: the Bluetooth link to the phone (NimBLE)",
        "kind": "stopped",
        "asked": "Parked by forge: budget: bp-9x0 has used $4.17 est. of its $4.00 budget.",
        "decision": "pick",
        "text": "Allow $4 more for this bead",
        "reason": "It is nearly done and in its second review round.",
    },
    {
        "ts": "2026-11-30T23:40:00-0500",
        "bead": "bp-zuc",
        "title": "src: connect the phone link",
        "kind": "question",
        "asked": "Parked by Ralph: Should the bag unlock by itself when the phone is near?",
        "decision": "escalate",
        "text": "",
        "reason": "what the product does when the owner is near is a product choice",
    },
]


def test_the_leads_decisions_read_as_entries_and_fit_the_pane() -> None:
    from forge import lead

    lines = lead.render_decisions(DECIDED, "Lead", "sam", True, width=68, height=40)
    text = "\n".join(lines)
    assert lines[0] == " LEAD'S DECISIONS · Lead   on"
    assert "2 decided · 1 passed to you" in text
    assert "22:57  The phone on the screen, and the pairing page  (bp-358)" in text
    flat = " ".join(text.split())
    assert "Tess asked: bp-358 says the home page's security panel" in flat
    assert "forge stopped it: budget: bp-9x0 has used $4.17" in flat
    assert "Lead chose: Allow $4 more for this bead" in flat
    assert "Why: It is nearly done" in flat
    assert "Passed to you: what the product does when the owner is near" in flat
    assert 'forge decide <task> "<what to do instead>" --fix' in flat
    assert all(len(row) <= 68 for row in lines)
    for word in ("Parked by", "escalate", "pick:"):
        assert word not in text, word
    # a short pane: the newest entries, each whole, and the top line stays
    short = lead.render_decisions(DECIDED, "Lead", "sam", True, width=68, height=12)
    assert len(short) <= 12 and short[0] == lines[0]
    assert "(bp-zuc)" in "\n".join(short) and "(bp-358)" not in "\n".join(short)
    assert "1 earlier" in "\n".join(short) or "2 earlier" in "\n".join(short)
    # nothing yet, and the lead off
    empty = "\n".join(lead.render_decisions([], "Lead", "sam", False, width=60, height=20))
    assert "LEAD'S DECISIONS · Lead   off" in empty
    assert "Nothing yet" in empty and "forge lead on" in empty


def test_the_decisions_are_one_frame_with_what_is_yours_in_yellow() -> None:
    from forge import lead

    width = 70
    plain_lines = lead.render_decisions(DECIDED, "Lead", "sam", True, width=width - 2, height=40)
    painted = style.paint_decisions(plain_lines, width)
    shown = [style.plain(row) for row in painted]
    assert shown[0].startswith(" ╭─ LEAD'S DECISIONS · Lead ") and shown[0].endswith("● on ╮")
    assert shown[-1].startswith(" ╰") and {len(row) for row in shown} == {width}
    yours = [row for row in painted if "Passed to you" in row]
    assert yours and all(style.YELLOW in row for row in yours)
    words = " ".join(" ".join(shown).replace("│", " ").split())
    assert "Lead chose: Add a SECURITY panel as a full-width strip" in words
    off = style.paint_decisions(lead.render_decisions([], "Lead", "sam", False, 60, 20), 62)
    assert style.plain(off[0]).endswith("○ off ╮")
