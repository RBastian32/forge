"""Whether a request needs a look before a plan.

The whole request is read, and no single word decides. A request is routine
when every part of it is a bounded edit to something that exists: a new name,
a corrected spelling, another colour. Such an edit is recognised by its form
and passes straight on, whatever the thing it names is called.

Everything else is a goal. A goal says what should become possible, and whether
it is possible rests on things the request does not hold: a source, a record,
a behaviour nobody has explained. So the burden is on "routine", and the reason
given for a look quotes the part of the request that is more than an edit. What
supports each part is found out afterwards, from documents and a sample, not
from the wording.

This takes microseconds and uses no model. A person can always ask for a look
anyway.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_ASKS = 12
MAX_ASK = 300
# A change to how something is worded or looks. What the thing is called
# ("Login", "Export", "Lap Times") is not what the request depends on.
EDIT = re.compile(
    r"^(please )?(rename|relabel|reword|rephrase|restyle|recolou?r|capitali[sz]e"
    r"|fix (the |a |that |this )?(typo|spelling|wording|grammar|punctuation)"
    r"|change the (label|text|title|wording|colou?r|font|icon|heading|caption)"
    r"|make .* (bold|italic|bigger|smaller|larger))\b"
)
# Words that open a description of behaviour: an edit does not come with one.
BEHAVIOUR = re.compile(
    r"\b(that|which|when|whenever|because|since|if|while|after|before|until|unless|whether"
    r"|why|how|so)\b"
)
# What a thing is called is not read for what it means ("the Why button",
# "the Import chart"): text in quotes, and a capitalised word where a name
# stands, after "the", "to" or the verb of the edit.
_QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|‘[^’]*’|`[^`]*`|(?<!\w)'[^']*'(?!\w)")
_NAMED = re.compile(
    r"(?i:\b(the|a|an|this|its|my|our|to|as|rename|relabel|called|named)\s+)[A-Z][\w-]*"
)
_HELD = re.compile(r"\x00(\d+)\x00")
NAME = "…"
# The rest of an edit's list, "... and the Load button": a few words that end
# on the word the edit itself ended on, and so name one more of the same.
MORE = re.compile(r"^(?:the|a|an|its|both|this|these|those) (?:[\w…-]+ ){0,2}([\w-]+)$")
_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
_CLAUSE = re.compile(
    r",\s*(?:and |then |but )?|\s+(?:and|then|but|plus|also|as well as|along with)\s+"
    r"|\s*[&+]\s*|\s*:\s+",
    re.IGNORECASE,
)
EDIT_WORDS = 14


@dataclass(frozen=True)
class Triage:
    needed: bool
    reasons: list[str] = field(default_factory=list)
    # The request, one sentence at a time, in the person's words.
    asks: list[str] = field(default_factory=list)


def _sentences(problem: str) -> list[str]:
    found = []
    for part in _SENTENCE.split(problem.strip()):
        text = " ".join(part.split()).rstrip(".;!").strip()
        if text:
            found.append(text)
    return found


def asks(problem: str) -> list[str]:
    """What the request asks for, sentence by sentence."""
    return triage(problem).asks


def _beyond(ask: str) -> list[str]:
    """The parts of one sentence that are more than a bounded edit."""
    beyond: list[str] = []
    held: list[str] = []

    def hold(found: re.Match[str]) -> str:
        held.append(found.group())
        return f"\x00{len(held) - 1}\x00"

    # A quoted name is kept whole: a comma or an "and" inside it divides nothing.
    last = ""
    for part in _CLAUSE.split(_QUOTED.sub(hold, ask.replace("\x00", " "))):
        clause = _HELD.sub(lambda found: held[int(found.group(1))], part).strip()
        if not clause:
            continue
        low = clause.casefold()
        # The clause with what things are called taken out.
        plain = _NAMED.sub(lambda found: f"{found.group(1)} {NAME}", _HELD.sub(NAME, part))
        plain = " ".join(plain.casefold().split())
        small = len(plain.split()) <= EDIT_WORDS and not BEHAVIOUR.search(plain)
        more = MORE.match(plain)
        if small and EDIT.match(low):
            last = plain.split()[-1]
        elif small and more and more.group(1) == last:
            pass
        else:
            last = ""
            beyond.append(clause)
    return beyond


def _quoted(parts: list[str], most: int = 3) -> str:
    shown = "; ".join(f"“{part[:160]}”" for part in parts[:most])
    return shown + (f" and {len(parts) - most} more" if len(parts) > most else "")


def triage(problem: str) -> Triage:
    # Every sentence is read. Only what is shown is cut short, and the
    # sentences that are more than an edit are shown before any other.
    read = [(ask, _beyond(ask)) for ask in _sentences(problem)]
    more = [i for i, (_, parts) in enumerate(read) if parts][:MAX_ASKS]
    edits = [i for i, (_, parts) in enumerate(read) if not parts][: MAX_ASKS - len(more)]
    beyond = [read[i] for i in sorted([*more, *edits])]
    wanted = [ask[:MAX_ASK] for ask, _ in beyond]
    goals = [ask[:MAX_ASK] for ask, parts in beyond if parts]
    if not goals:
        return Triage(False, [], wanted)
    if all(parts == [ask] or len(parts) > 1 for ask, parts in beyond):
        # Nothing in it is an edit: the sentences are quoted whole.
        count = "one thing" if len(goals) == 1 else f"{len(goals)} things"
        reason = (
            f"it asks for {count} that no edit to what exists would give, and nothing yet says "
            f"what that rests on: {_quoted(goals)}"
        )
    else:
        parts = [part for _, found in beyond for part in found]
        reason = f"part of it is more than an edit to what exists: {_quoted(parts)}"
    return Triage(True, [reason], wanted)
