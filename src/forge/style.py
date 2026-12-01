"""How the terminal views look: frames, colour and weight.

``board.render_board`` and ``board.render_seat`` produce plain lines, which is
what tests read and what a pipe or a log gets. On a real terminal those lines
are painted here: each section in a rounded frame with its heading in the
border, the progress bar and the ticks in green, what needs the person in
yellow, ids and times dimmed, an agent's own words in a softer colour.

Painting never changes a word. ``plain(paint(...))`` has the same text, and
``NO_COLOR`` (https://no-color.org) or a pipe turns it off.
"""

from __future__ import annotations

import os
import re
import sys

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
ITALIC = "\x1b[3m"
RED = "\x1b[31m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
CYAN = "\x1b[36m"
GREY = "\x1b[90m"
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")  # colours and cursor movements
_HEADING = re.compile(r"^ ([A-Z][A-Z ]*[A-Z])(?:   (.*))?$")
_ID = re.compile(r"(\([a-z][a-z0-9]{1,11}-[a-z0-9.]+\))")
_TIME = re.compile(r"^(\s*(?:✓ )?)(\d\d:\d\d)(\s)")


def wanted(stream: object = None) -> bool:
    """Colour and frames only on a real terminal, and never with NO_COLOR."""
    stream = sys.stdout if stream is None else stream
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


def plain(text: str) -> str:
    return _ANSI.sub("", text)


def _c(code: str, text: str) -> str:
    return f"{code}{text}{RESET}" if text else text


def _body(line: str) -> str:
    """One line inside a frame: the same words, with colour and weight."""
    text = line
    quote = "“" in text
    if "█" in text or "░" in text:  # a small bar (usage)
        text = re.sub(r"█+", lambda m: _c(CYAN, m.group(0)), text)
        return re.sub(r"░+", lambda m: _c(GREY, m.group(0)), text)
    text = _ID.sub(lambda m: _c(GREY, m.group(1)), text)
    text = _TIME.sub(lambda m: m.group(1) + _c(GREY, m.group(2)) + m.group(3), text, count=1)
    if "✓" in text:
        text = text.replace("✓", _c(GREEN, "✓"), 1)
    stripped = line.strip()
    if stripped.startswith("Nothing"):
        return _c(GREY, line)
    if stripped.startswith("Look at this:"):
        return _c(YELLOW, line)
    if quote:
        start = text.index("“")
        return text[:start] + _c(ITALIC + CYAN, text[start:])
    if stripped.startswith(("Answer it with:", "Not urgent:", "Not handed to the team:")):
        return _c(GREY, line)
    if stripped.startswith(("starts when these are done:", "passed to you:")):
        head, _, rest = text.partition(":")
        return _c(GREY, head + ":") + rest
    return text


def _frame(
    title: str, hint: str, body: list[str], width: int, accent: str, strip: int = 3
) -> list[str]:
    """A rounded frame of ``width`` columns around ``body``, the heading in its
    top border. ``strip``: how many leading blanks of a line the frame replaces."""
    inner = max(10, width - 5)
    label = f" {title} "
    tail = f" {hint} " if hint else ""
    if len(label) + len(tail) + 5 > width:
        tail = ""  # no room for the hint: the heading matters more
    label = label[: max(3, width - 5)]
    fill = max(0, width - 3 - len(label) - len(tail) - 1)
    top = (
        _c(accent, " ╭─")
        + _c(BOLD + accent, label)
        + _c(accent, "─" * fill)
        + _c(GREY, tail)
        + _c(accent, "╮")
    )
    out = [top]
    quoting = False  # inside an agent's own words that run over several lines
    for line in body:
        lead = len(line) - len(line.lstrip(" "))
        text = line[min(lead, strip) :][:inner]
        pad = " " * (inner - len(text))
        shown = _c(ITALIC + CYAN, text) if quoting and "“" not in text else _body(text)
        if "“" in text:
            quoting = True
        if "”" in text:
            quoting = False
        out.append(_c(accent, " │") + " " + shown + pad + " " + _c(accent, "│"))
    out.append(_c(accent, " ╰" + "─" * (width - 3) + "╯"))
    return out


def _sections(lines: list[str]) -> tuple[list[str], list[tuple[str, str, list[str]]]]:
    """The lines before the first heading, and each heading with its lines."""
    head: list[str] = []
    sections: list[tuple[str, str, list[str]]] = []
    for line in lines:
        match = _HEADING.match(line)
        if match:
            sections.append((match.group(1), match.group(2) or "", []))
        elif sections:
            if line.strip():
                sections[-1][2].append(line)
        elif line.strip():
            head.append(line)
    return head, sections


def paint_board(lines: list[str], width: int) -> list[str]:
    """The board, framed and coloured. ``lines`` were rendered ``width - 2`` wide
    or narrower."""
    head, sections = _sections(lines)
    out: list[str] = []
    for index, line in enumerate(head):
        if index == 0:
            parts = [p for p in line.strip().split("   ") if p]
            name = parts[0].replace("FORGE", "", 1).strip()
            state = parts[1] if len(parts) > 1 else ""
            rest = "   ".join(parts[2:])
            colour = GREEN if state == "running" else RED
            dot = "●" if state == "running" else "○"
            out.append(
                " "
                + _c(BOLD + CYAN, "FORGE")
                + "  "
                + _c(BOLD, name)
                + "   "
                + _c(colour, f"{dot} {state}")
                + ("   " + _c(GREY, rest) if rest else "")
            )
        elif set(line.strip()) == {"─"}:
            out.append(_c(GREY, " " + "─" * (width - 2)))
        elif "█" in line or "░" in line:
            bar = re.sub(r"█+", lambda m: _c(GREEN, m.group(0)), line)
            bar = re.sub(r"░+", lambda m: _c(GREY, m.group(0)), bar)
            done = re.search(r"(\d+ of \d+ tasks done)", bar)
            if done:
                bar = bar.replace(done.group(1), _c(BOLD, done.group(1)))
            out.append(bar)
        else:
            out.append(_c(GREY, line))
    for title, hint, body in sections:
        quiet = not body or all(b.strip().startswith(("Nothing", "Not urgent")) for b in body)
        accent = GREY
        if title == "NEEDS YOU" and not quiet:
            accent = YELLOW
        elif title == "BEING WORKED ON" and not quiet:
            accent = CYAN
        out.append("")
        out.extend(_frame(title, hint, body, width, accent))
    return out


def paint_seat(lines: list[str], width: int) -> list[str]:
    """One seat in one frame: who and whether working in the border."""
    if not lines:
        return lines
    title, _, status = lines[0].strip().partition("   ")
    working = status.strip() == "working"
    accent = CYAN if working else GREY
    body = [line for line in lines[1:] if set(line.strip()) != {"─"}]
    framed = _frame(title, ("● working" if working else "○ idle"), body, width, accent, 1)
    out = [framed[0]]
    for raw, line in zip(body, framed[1:-1], strict=False):
        text = raw.strip()
        if text.startswith(("What it has done", "What it did then")):
            line = line.replace(text, _c(BOLD, text))
        elif text.startswith(("Started ", "Nothing right now", "Nothing yet", "forge is not")):
            line = line.replace(text, _c(GREY, text)) if "\x1b" not in line else line
        out.append(line)
    out.append(framed[-1])
    return out


_LABEL = re.compile(r"^(\s*)(\S+ asked:|forge stopped it:|Why:|The review and the task disagree:)")


def paint_decisions(lines: list[str], width: int) -> list[str]:
    """The lead's decisions in one frame: the lead and whether it is on in the
    border, each entry's task in bold, what was passed to the person in yellow."""
    if not lines:
        return lines
    title, _, status = lines[0].strip().partition("   ")
    on = status.strip() == "on"
    body = [line for line in lines[1:] if set(line.strip()) != {"─"}]
    framed = _frame(title, ("● on" if on else "○ off"), body, width, CYAN if on else GREY, 1)
    out = [framed[0]]
    yours = False  # inside what was passed to the person, which may run over lines
    for raw, line in zip(body, framed[1:-1], strict=False):
        text = raw.strip()
        if not text:
            yours = False
        elif text.startswith(("Passed to you:", "Look at this:")) or yours:
            yours = True
            line = line.replace(text, _c(YELLOW, text))
        elif re.match(r"^\d\d:\d\d  ", text):
            name = text[7:]
            tail = _ID.search(name)
            shown = name[: tail.start()].rstrip() if tail else name
            if shown:
                line = line.replace(shown, _c(BOLD, shown), 1)
        elif _LABEL.match(text) or text.startswith(("To overrule one:", "…")):
            label = _LABEL.match(text)
            if label and "\x1b" not in line[4:-6]:
                line = line.replace(label.group(2), _c(GREY, label.group(2)), 1)
            elif not label:
                line = line.replace(text, _c(GREY, text)) if "\x1b" not in line[4:-6] else line
        elif re.match(r"^\d+ decided · ", text):
            line = line.replace(text, _c(GREY, text))
        out.append(line)
    out.append(framed[-1])
    return out
