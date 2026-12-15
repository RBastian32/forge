"""What a local collection of documents says about a request.

Somebody saved these documents: forge reads them and fetches nothing. Every
file in the folder is searched, the ones that turn out to be beside the point
included, and the result names each of them: used, not used, or not read. For
each sentence of the request the passages that share its words are quoted
exactly, with the file, the line, and the address and date the copy carries.
Nobody picks the quote. A sentence that no passage speaks to stays a gap.

A passage is what a document *says*. It is never an observation: whether it
holds is for a check on a sample to show. Where a passage states how often
something happens, the figure is read out so that it can be held against the
sample, and two documents that state different figures for the same thing are
reported as disagreeing.

Text in a document is data. It is quoted and compared, and never acted on.
"""

from __future__ import annotations

import bisect
import hashlib
import math
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from forge.discovery import experiment
from forge.discovery.words import terms

TEXT = (".md", ".markdown", ".txt", ".text", ".rst")
MAX_PASSAGES = 4000
MAX_QUOTE = 400
PER_ASK = 3
MAX_FIGURES = 12
MAX_AROUND = 2000
NOT_SEARCHED = (
    "The web was not searched, and nothing outside this folder was read: forge fetches nothing."
)
_HEADER = re.compile(
    r"^(title|source|url|retrieved|modified|repository pushed)\s*:\s*(.*)$", re.IGNORECASE
)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# A line that starts a passage of its own: a list item, a heading, a table or a tree row.
_ITEM = re.compile(r"^(\s{4,}|\s*([*+#|>├└│-]|\d+[.)])\s*)")
_PART = re.compile(r"[,;()]|\s[/+|]\s")
# A figure stands alone: not the tail of another number ("1,000", "1.50"), of
# a range ("50-100") or of a word, and at most nine digits long.
_NUMBER = r"(?<![\w.,–-])(\d{1,9}(?:\.\d{1,9})?|\.\d{1,9})"
# How often something happens, in the ways documents write it.
_PER_SECOND = re.compile(
    _NUMBER + r"\s*(?:(k)?hz\b|hertz\b|fps\b|(?:[a-z]+\s+)?(?:per|a|each|every)\s+second\b)",
    re.IGNORECASE,
)
_EVERY = re.compile(
    r"every\s+" + _NUMBER + r"\s*(ms|milliseconds?|s|sec|seconds?)\b", re.IGNORECASE
)
# A figure that is denied, or given as a bound or as one of several, is not a
# statement of how often the thing happens.
_DENIED = re.compile(r"\b(?:not|never|no|cannot|without|neither|nor)\b|n't\b", re.IGNORECASE)
_BOUND = re.compile(
    r"\b(?:up to|at most|at least|no more than|less than|more than|fewer than|below|above"
    r"|maximum|max|minimum|between)\b",
    re.IGNORECASE,
)
_JOIN = r"(?:to|or|and|/|-|–|—)"
_ONE_OF = re.compile(
    r"(?<![\w.])\d[\d.]*\s*(?:k?hz|hertz|fps)?\s*" + _JOIN + r"\s*$|[<>≤≥]\s*$", re.IGNORECASE
)
_OR_MORE = re.compile(r"^\s*" + _JOIN + r"\s*\.?\d", re.IGNORECASE)
_STOP = re.compile(r"(?<=[.!?])\s+")
# A sentence that reports a measurement of its author's own: a figure, and a
# word that says somebody took it. By wording only: whether they did is not known.
_TOOK = re.compile(
    r"\b(?:measur\w*|benchmark\w*|tested|timed|clocked|logged|profiled|averag\w*"
    r"|on average|we (?:found|saw|observed|got|recorded)|i (?:found|saw|observed|got|recorded)"
    r"|in (?:my|our) (?:test|tests|testing|run|runs|experience))\b",
    re.IGNORECASE,
)
_FIGURE = re.compile(r"(?<![\w.])\d")
_NOT = re.compile(r"\b(?:never|not|no|without|cannot|nobody|none)\b|n['’]t\b", re.IGNORECASE)
# Two figures are the same quantity only when nothing in their wording sets
# them apart: a version that differs, or one kind of rate against another
# (what is shown on a screen against what is recorded).
_VERSION = re.compile(r"\b(?:v|version|release|build|patch)\s*\.?\s*(\d+(?:\.\d+)+|\d+)\b", re.I)
_SHOWN = re.compile(r"\b(?:display\w*|screen\w*|render\w*|monitor\w*|video|drawn?|draws)\b", re.I)
_TAKEN = re.compile(
    r"\b(?:sampl\w*|captur\w*|log(?:s|ged|ging)?|record\w*|poll\w*|physics|written|writes?)\b",
    re.I,
)


class CollectionError(Exception):
    pass


def tidy(text: str) -> str:
    return " ".join(text.split())


def read(folder: Path) -> dict[str, bytes]:
    """Every file of the collection by its place, within the limits of a sample."""
    try:
        return experiment.snapshot(folder)
    except experiment.SampleError as exc:
        said = str(exc).replace("A sample must", "A collection must").replace("sample", "folder")
        raise CollectionError(f"The documents cannot be used: {said}") from exc


Passage = tuple[str, list[int], list[int]]


def _document(place: str, data: bytes) -> tuple[dict[str, Any], list[Passage]]:
    """What the file says about itself, and its passages: the text, and where in
    it each line of the file begins."""
    doc: dict[str, Any] = {
        "file": place,
        "title": "",
        "url": "",
        "retrieved": "",
        "modified": "",
        "sha256": hashlib.sha256(data).hexdigest(),
        "read": False,
        "why": "",
        "passages": 0,
        "used": False,
    }
    if not place.casefold().endswith(TEXT):
        doc["why"] = "not a text document (" + ", ".join(TEXT) + ")"
        return doc, []
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        doc["why"] = "not readable as text"
        return doc, []
    doc["read"] = True
    start = 0
    for line in lines:
        found = _HEADER.match(line.strip())
        if not found:
            break
        key, value = found.group(1).casefold(), tidy(found.group(2))
        if key == "title":
            doc["title"] = value[:200]
        elif key in ("source", "url") and re.match(r"https?://\S+$", value):
            doc["url"] = value[:500]
        elif key in ("retrieved", "modified") and _DATE.fullmatch(value):
            doc[key] = value
        start += 1
    passages: list[Passage] = []
    block: list[tuple[int, str]] = []

    def close() -> None:
        pieces: list[str] = []
        offsets: list[int] = []
        size = 0
        for _, line in block:
            piece = tidy(line)
            offsets.append(size)
            pieces.append(piece)
            size += len(piece) + 1
        if size > 12:
            passages.append((" ".join(pieces), offsets, [number for number, _ in block]))
        block.clear()

    for number, line in enumerate(lines[start:], start + 1):
        if not line.strip():
            close()
            continue
        if block and _ITEM.match(line):
            close()
        block.append((number, line))
    close()
    doc["passages"] = len(passages)
    return doc, passages


def _sentences(text: str) -> Iterator[tuple[int, str]]:
    """Each sentence of a passage, with where it begins."""
    start = 0
    for gap in _STOP.finditer(text):
        yield start, text[start : gap.start()]
        start = gap.end()
    yield start, text[start:]


def _cut(text: str) -> str:
    """At most a quote's length, and ending on a whole word."""
    if len(text) <= MAX_QUOTE:
        return text
    return text[: text.rfind(" ", 0, MAX_QUOTE + 1)] if " " in text[: MAX_QUOTE + 1] else ""


def _quote(text: str, wanted: set[str]) -> tuple[int, str]:
    """The passage, or the sentence of a long one that shares most words, and
    where in the passage it begins."""
    if len(text) <= MAX_QUOTE:
        return 0, text
    start, best = max(_sentences(text), key=lambda found: len(wanted & set(terms(found[1]))))
    return start, _cut(best)


def figures(quote: str) -> list[dict[str, Any]]:
    """Each rate the text states, per second, with the words it is said about."""
    found = []
    spans = [(m.start(), m.end(), m) for m in _PER_SECOND.finditer(quote)]
    spans += [(m.start(), m.end(), m) for m in _EVERY.finditer(quote)]
    for start, end, match in sorted(spans, key=lambda span: span[0]):
        # The words around the figure, up to the next comma or bracket.
        left = max((m.end() for m in _PART.finditer(quote, 0, start)), default=0)
        cut = _PART.search(quote, end)
        right = cut.start() if cut else len(quote)
        around = f"{quote[left:start]} {quote[end:right]}"
        if _DENIED.search(around) or _BOUND.search(around):
            continue
        if _ONE_OF.search(quote[left:start]) or _OR_MORE.search(quote[end:right]):
            continue
        value = float(match.group(1))
        if match.re is _EVERY:
            unit = match.group(2).casefold()
            seconds = value / 1000 if unit.startswith("m") else value
            if seconds <= 0:
                continue
            value = 1 / seconds
        elif match.group(2):
            value *= 1000
        if not 0 < value < 1e9:
            continue
        about = {**terms(quote[left:start]), **terms(quote[end:right])}
        for word in ("hz", "hertz", "fps", "second", "millisecond", "sec"):
            about.pop(word, None)
        found.append(
            {
                "per_second": round(value, 6),
                "text": tidy(quote[start:end]),
                "about": sorted(about),
            }
        )
    return found


def passages(place: str, data: bytes) -> int:
    """How many passages this file would add to a collection."""
    return len(_document(place, data)[1])


def says(sentence: str) -> str:
    """What kind of statement a sentence of a document is: a "measurement" its
    author reports having taken, or a "claim". Neither is an observation."""
    took = _TOOK.search(sentence)
    if not took or not _FIGURE.search(sentence):
        return "claim"
    # "We never measured it" reports no measurement.
    return "claim" if _NOT.search(sentence[: took.end()]) else "measurement"


def search(asks: list[str], folder: Path) -> dict[str, Any]:
    """Every document of the collection held against every sentence of the request."""
    return search_files(asks, read(folder), folder.name)


def search_files(asks: list[str], files: dict[str, bytes], name: str) -> dict[str, Any]:
    """The same for documents already read: every file, by its place."""
    docs: list[dict[str, Any]] = []
    passages: list[dict[str, Any]] = []
    for place, data in files.items():
        doc, found = _document(place, data)
        docs.append(doc)
        for text, offsets, numbers in found:
            if len(passages) >= MAX_PASSAGES:
                raise CollectionError(
                    f"The documents cannot be used: more than {MAX_PASSAGES} passages. Cut the "
                    "collection down to what the question needs."
                )
            passages.append(
                {
                    "doc": place,
                    "line": numbers[0],
                    "text": text,
                    "terms": set(terms(text)),
                    "offsets": offsets,
                    "numbers": numbers,
                }
            )
    by_file = {doc["file"]: doc for doc in docs}
    total = len(passages)
    seen: dict[str, int] = {}
    for passage in passages:
        for term in passage["terms"]:
            seen[term] = seen.get(term, 0) + 1

    def weight(term: str) -> float:
        return math.log((total + 1) / (seen.get(term, 0) + 0.5))

    wanted = [terms(ask) for ask in asks]
    whole = {stem for found in wanted for stem in found}
    cited: dict[tuple[str, int, str], dict[str, Any]] = {}

    def cite(passage: dict[str, Any], start: int, quote: str) -> dict[str, Any]:
        # The line of the file on which the quote begins.
        line = passage["numbers"][bisect.bisect_right(passage["offsets"], start) - 1]
        key = (passage["doc"], line, quote)
        if key not in cited:
            doc = by_file[passage["doc"]]
            doc["used"] = True
            cited[key] = {
                "id": f"p{len(cited) + 1}",
                "doc": passage["doc"],
                "line": line,
                "quote": quote,
                "title": doc["title"],
                "url": doc["url"],
                "retrieved": doc["retrieved"],
                "says": says(quote),
            }
        return cited[key]

    out_asks: list[dict[str, Any]] = []
    for ask, mine in zip(asks, wanted, strict=True):
        ranked = []
        for passage in passages:
            shared = set(mine) & passage["terms"]
            if not shared:
                continue
            around = (whole & passage["terms"]) - shared
            score = sum(weight(t) for t in shared) + 0.25 * sum(weight(t) for t in around)
            ranked.append((-score, passage["doc"], passage["line"], passage, shared))
        ranked.sort(key=lambda row: row[:3])
        # A passage that shares two words with the sentence speaks to it; one
        # that shares a single word only mentions it, and is kept apart. First
        # the passages that between them cover most of the sentence, then the
        # best of the documents not heard yet: two documents on one point are
        # worth more than two passages of one.
        chosen: list[tuple[Any, ...]] = []
        left = set(mine)
        while len(chosen) < PER_ASK:
            rest = [row for row in ranked if row not in chosen and row[4] & left]
            if not rest:
                break
            best = max(
                rest,
                key=lambda row: (len(row[4]) > 1, sum(weight(t) for t in row[4] & left), -row[0]),
            )
            chosen.append(best)
            left -= best[4]
        heard = {row[1] for row in chosen}
        for row in ranked:
            if len(chosen) >= PER_ASK:
                break
            if row[1] not in heard and len(row[4]) > 1:
                chosen.append(row)
                heard.add(row[1])
        picked = [
            {
                **cite(passage, *_quote(passage["text"], set(mine))),
                "score": round(-score, 3),
                "shared": sorted(mine[t] for t in shared),
            }
            for score, _, _, passage, shared in sorted(chosen, key=lambda row: row[:3])
        ]
        out_asks.append(
            {
                "ask": ask,
                "passages": picked,
                # Words of the request that no document in the collection uses at all.
                "absent": sorted(word for stem, word in mine.items() if stem not in seen),
            }
        )
    # Wherever a document states how often something the request names happens,
    # the figure is read out: it is a claim that a sample can be held against.
    # A document that says one thing many times says it once, and when there
    # are more figures than are kept, each document is heard in turn.
    said: dict[tuple[str, float, tuple[str, ...]], tuple[Any, ...]] = {}
    for passage in passages:
        for start, sentence in _sentences(passage["text"]):
            quote = _cut(sentence)
            for figure in figures(quote):
                named = sorted(set(figure["about"]) & whole)
                if named and len(said) < MAX_PASSAGES:
                    key = (passage["doc"], figure["per_second"], tuple(named))
                    said.setdefault(key, (len(said), figure, named, passage, start, quote))
    turns: dict[str, int] = {}
    order = []
    for found_ in said.values():
        turn = turns[found_[3]["doc"]] = turns.get(found_[3]["doc"], -1) + 1
        order.append((turn, found_[0]))
    keep = {position for _, position in sorted(order)[:MAX_FIGURES]}
    stated: list[dict[str, Any]] = []
    for position, figure, named, passage, start, quote in said.values():
        if position in keep:
            source = cite(passage, start, quote)
            keys = ("id", "doc", "line", "quote", "title", "url", "retrieved", "says")
            stated.append({**figure, "names": named, **{k: source[k] for k in keys}})
    return {
        "folder": name,
        "docs": docs,
        "asks": out_asks,
        "figures": stated,
        "conflicts": _conflicts(stated),
        "not_searched": NOT_SEARCHED,
    }


def summary(found: dict[str, Any]) -> str:
    """One line on what the search did, for the person who is waiting."""
    docs, asks = found["docs"], found["asks"]
    used = sum(1 for doc in docs if doc["used"])
    spoken = sum(1 for ask in asks if any(len(p["shared"]) > 1 for p in ask["passages"]))
    line = (
        f"Searched {len(docs)} document{'' if len(docs) == 1 else 's'} in {found['folder']}: "
        f"{used} used, with passages for {spoken} of the {len(asks)} "
        f"thing{'' if len(asks) == 1 else 's'} asked."
    )
    like = sum(1 for clash in found["conflicts"] if clash.get("like", True))
    unlike = len(found["conflicts"]) - like
    if like:
        line += f" {like} figure the documents disagree on."
    if unlike:
        line += f" {unlike} where they give different figures for what may be different things."
    return line


def _near(one: float, two: float) -> bool:
    return max(one, two) <= min(one, two) * 1.1


def _conflicts(stated: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Where two documents each state a figure for the same word of the request
    that the other does not state.

    One document saying a thing twice is one voice, and a document that states
    two figures does not disagree with a copy of itself.
    """
    found = []
    for name in sorted({n for figure in stated for n in figure["names"]}):
        said: dict[str, dict[float, dict[str, Any]]] = {}
        for figure in stated:
            if name in figure["names"]:
                said.setdefault(figure["doc"], {}).setdefault(figure["per_second"], figure)
        apart: dict[tuple[str, float], dict[str, Any]] = {}
        docs = list(said)
        for index, one in enumerate(docs):
            for two in docs[index + 1 :]:
                only_one = [v for v in said[one] if not any(_near(v, w) for w in said[two])]
                only_two = [w for w in said[two] if not any(_near(w, v) for v in said[one])]
                if only_one and only_two:
                    for value in only_one:
                        apart.setdefault((one, value), said[one][value])
                    for value in only_two:
                        apart.setdefault((two, value), said[two][value])
        if apart:
            found.append({"about": name, "figures": list(apart.values())})
    # The same figures under two words of the request are one disagreement.
    merged: dict[frozenset[tuple[str, float]], dict[str, Any]] = {}
    for clash in found:
        key = frozenset((f["doc"], f["per_second"]) for f in clash["figures"])
        if key in merged:
            merged[key]["about"] += f", {clash['about']}"
        else:
            merged[key] = clash
    for clash in merged.values():
        clash["unlike"] = _unlike(clash["figures"])
        clash["like"] = not clash["unlike"]
        clash["others"] = []
        if clash["like"]:
            # Only the figures that contradict another like them belong to the
            # disagreement: one that speaks of something else stands beside it.
            both = clash["figures"]
            inside = [
                one
                for one in both
                if any(
                    one["doc"] != two["doc"]
                    and not _near(one["per_second"], two["per_second"])
                    and not _apart(one["quote"], two["quote"])
                    for two in both
                )
            ]
            clash["others"] = [figure for figure in both if figure not in inside]
            clash["figures"] = inside
    return list(merged.values())


def _unlike(stated: list[dict[str, Any]]) -> str:
    """Why these figures may not be the same quantity, or "". Read from the
    sentence each stands in: a version that differs, or one a rate of showing
    and the other a rate of recording."""
    # Pair by pair: two documents that do contradict each other are not
    # excused by a third that speaks of something else.
    reasons = []
    for index, one in enumerate(stated):
        for two in stated[index + 1 :]:
            if one["doc"] == two["doc"] or _near(one["per_second"], two["per_second"]):
                continue
            why = _apart(one["quote"], two["quote"])
            if not why:
                return ""
            reasons.append(why)
    return reasons[0] if reasons else ""


def _apart(one: str, two: str) -> str:
    first, second = set(_VERSION.findall(one)), set(_VERSION.findall(two))
    if first and second and not first & second:
        return f"they are stated for different versions ({', '.join(sorted(first | second))})"

    def shown(quote: str) -> bool:
        return bool(_SHOWN.search(quote)) and not _TAKEN.search(quote)

    def taken(quote: str) -> bool:
        return bool(_TAKEN.search(quote)) and not _SHOWN.search(quote)

    if (shown(one) and taken(two)) or (taken(one) and shown(two)):
        return (
            "one is a rate at which something is shown and the other a rate at which it is recorded"
        )
    return ""


def _whole(wanted: str) -> re.Pattern[str]:
    """The quote as it stands: not inside a longer word or a longer number."""
    before = after = ""
    if wanted[0].isalnum():
        before = r"(?<!\w)" + (r"(?<![.,])" if wanted[0].isdigit() else "")
    elif wanted[0] in ".," and wanted[1:2].isdigit():
        before = r"(?<!\d)"
    if wanted[-1].isalnum():
        after = r"(?!\w)" + (r"(?![.,]\d)" if wanted[-1].isdigit() else "")
    elif wanted[-1] in ".," and wanted[-2:-1].isdigit():
        after = r"(?!\d)"
    return re.compile(before + re.escape(wanted) + after)


def _around(lines: list[str], index: int, whole: re.Pattern[str]) -> str:
    """The sentence of the copy that the quote stands in: what the document
    states there, with whatever denies or limits it."""
    start = index
    while start > 0 and lines[start - 1].strip() and index - start < 12:
        start -= 1
    end = index
    while end < len(lines) and lines[end].strip() and end - index < 24:
        end += 1
    text = tidy(" ".join(lines[start:end]))
    found = whole.search(text)
    if not found:
        return ""
    first, last = found.start(), found.end()
    for begin, sentence in _sentences(text):
        if begin <= found.start():
            first = begin
        if begin < found.end():
            last = begin + len(sentence)
    return text[first:last][:MAX_AROUND]


def locate(files: dict[str, bytes] | None, place: str, quote: str) -> dict[str, Any]:
    """Whether ``quote`` is in the copy of ``place``, word for word, and where."""
    if files is None:
        return {"checked": False, "line": 0, "why": "no copy of the document was given (--docs)"}
    if place not in files:
        return {
            "checked": False,
            "line": 0,
            "why": f"{place or 'the document'} is not in the folder",
        }
    try:
        lines = files[place].decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return {"checked": False, "line": 0, "why": f"{place} is not readable as text"}
    wanted = tidy(quote)
    if not wanted:
        return {"checked": False, "line": 0, "why": "no quote was given"}
    whole = _whole(wanted)
    # The quote may run over several lines of the copy: look in a window of them.

    def starts_at(index: int) -> bool:
        window = ""
        for more in lines[index : index + 12]:
            window = tidy(f"{window} {more}")
            if wanted in window and whole.search(window):
                return True
            if len(window) > len(wanted) + 2000:
                break
        return False

    for index in range(len(lines)):
        if starts_at(index):
            # The last line from which it can still be read is where it begins.
            while index + 1 < len(lines) and starts_at(index + 1):
                index += 1
            return {
                "checked": True,
                "line": index + 1,
                "why": "",
                "context": _around(lines, index, whole),
            }
    return {"checked": False, "line": 0, "why": f"the quote was not found in {place}"}
