"""The words of a request, a document or a column name, made comparable.

Nothing here knows a subject. A request and a document are about the same
thing when they share words that carry meaning, so the small words of English
are left out and the endings that only mark number or tense are taken off.
What comes out is used for matching and is never shown: a report quotes the
person's and the document's own words.
"""

from __future__ import annotations

import re


def _set(text: str) -> frozenset[str]:
    return frozenset(text.split())


SMALL = _set(
    """
    a an the and or but if then else so than that this these those there here it its
    i me my mine we us our ours you your yours he she they them their his her hers
    is are was were be been being am do does did done doing have has had having
    will would can could should shall may might must
    to of in on at by for from with without into onto over under about after before
    between through during up down out off as not no nor only just also too very
    what which who whom whose when where why how
    all any each every some such more most other another same own both few many much
    get got let make made see show tell use using want need still actually really please
    one two per via etc
    """
)
_WORD = re.compile(r"[a-z][a-z0-9]*")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def stem(word: str) -> str:
    """One form for a word and its plural, its past and its -ing form."""
    w = word
    if len(w) > 4 and w.endswith(("ied", "ies")):
        w = w[:-3] + "y"
    elif w.endswith("sses"):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    if len(w) > 5 and w.endswith("ing"):
        w = w[:-3]
        if len(w) > 3 and w[-1] == w[-2]:
            w = w[:-1]
    elif len(w) > 4 and w.endswith("ed"):
        w = w[:-2]
    if len(w) > 3 and w.endswith("e"):
        w = w[:-1]
    if len(w) > 3 and w.endswith("v"):
        w = w[:-1] + "f"
    return w


def terms(text: str) -> dict[str, str]:
    """The words of ``text`` that carry meaning: stem -> the word as written."""
    found: dict[str, str] = {}
    for word in _WORD.findall(_CAMEL.sub(" ", text).casefold()):
        if word in SMALL or len(word) < 3:
            continue
        found.setdefault(stem(word), word)
    return found
