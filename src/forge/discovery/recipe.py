"""An experiment drafted for a question the table probes cannot answer.

The three table probes say what a table holds, how far apart its rows are and
how options compare row by row. Two kinds of question are left over, and for
each an experiment can be drafted from the request and the tables alone, in
the closed language the interpreter reads (``machine``):

- *How does the shape of a curve go with an outcome?* The request names a
  signal that one table records many times for each unit, a word for a part of
  its shape (how it rises, how long it is held, how it falls, its peak), and
  an outcome that another table gives once for each unit. The experiment
  measures that part of the shape for every unit and asks whether it goes with
  the outcome.
- *Do the options still differ when rows that belong together are counted
  once?* Where every row of a block (a session, a batch, a place) has the same
  option, the rows of a block are repeated samples of one thing. The
  experiment compares blocks, not rows.

Nothing here knows a subject. The words of the request choose the columns, as
they do for the probes, and a small list of words about curves chooses the
measure. A draft says which sentence of the request it answers, what it
predicts, and the rule by which it will be judged: how many units are needed,
how strong and how unlikely by chance a result must be. All of that is fixed
before anything runs, and a draft is only a proposal: ``vet`` decides whether
it may run.
"""

from __future__ import annotations

import csv
import io
import time
from typing import Any

from forge.discovery.words import stem, terms

LANGUAGE = "forge-experiment/1"
# The same language with two steps that keep rows (``within``, ``among``). Only
# a follow-up check is drafted in it (``iterate``): the first pass never is.
RESTRICTED = "forge-experiment/2"
MAX_DRAFTS = 3
DRAFT_SECONDS = 2.0


class DraftLimit(Exception):
    """Do not use a partial set of checks to endorse a choice."""


def _check_time(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise DraftLimit("Experiment drafting exceeded its time budget. Try a smaller sample.")


MAX_ROWS = 20000
MAX_COLUMNS = 60
MAX_TABLES = 20
MAX_OPTIONS = 6
SEED = 20261215
# Enough units for a result to be told from chance: eight for a relation, four
# of each option for a comparison (with fewer, even a perfect result turns up
# by chance more than once in twenty).
RELATE = {"min_units": 8, "chance": 0.05, "strength": 0.5, "shuffles": 1000, "seed": SEED}
COMPARE = {"min_units": 4, "chance": 0.05, "strength": 0.9, "shuffles": 1000, "seed": SEED}
CONTROLS = ["planted", "shuffle", "order"]
# Words a person uses for a part of a curve. About curves in general: nothing
# here says what the curve is of.
CUES: dict[str, tuple[str, ...]] = {
    "fall_time": ("release", "released", "decay", "fall", "falls", "drop", "drops", "taper"),
    "rise_time": ("ramp", "rise", "rises", "onset", "attack", "application", "apply", "climb"),
    "hold_time": ("hold", "held", "dwell", "sustain", "duration"),
    "peak": ("peak", "maximum", "hardest", "strongest"),
}
# Words that ask for a choice between options.
CHOICE = frozenset(
    ("compare", "comparison", "versus", "which", "better", "best", "differ", "difference")
)
PLAIN = {
    "fall_time": "how long it takes to come down from its highest point",
    "rise_time": "how long it takes to reach its highest point",
    "hold_time": "how long it stays up",
    "peak": "how high it gets",
}
_CUE = {stem(word): measure for measure, words in CUES.items() for word in words}

Table = tuple[list[str], list[list[str]]]


def tables(files: dict[str, bytes]) -> dict[str, Table]:
    """Every table of the sample that can be read: its header and its rows."""
    found: dict[str, Table] = {}
    for place, data in sorted(files.items()):
        if not place.casefold().endswith((".csv", ".tsv")):
            continue
        if len(found) >= MAX_TABLES:
            break
        try:
            text = data.decode("utf-8")
            reader = csv.reader(
                io.StringIO(text, newline=""),
                delimiter="\t" if place.casefold().endswith(".tsv") else ",",
                strict=True,
            )
            header = [cell.strip() for cell in next(reader, [])]
            rows = [[cell.strip() for cell in row] for row in reader if any(c.strip() for c in row)]
        except (UnicodeDecodeError, csv.Error):
            continue
        usable = header and all(header) and len(set(header)) == len(header)
        # A table wider than the interpreter reads is not scanned here either:
        # this runs outside the cell, so its work is bounded by the same sizes.
        usable = usable and len(header) <= MAX_COLUMNS
        if usable and rows and len(rows) <= MAX_ROWS and all(len(r) == len(header) for r in rows):
            found[place] = (header, rows)
    return found


def _number(text: str) -> bool:
    try:
        return float(text) == float(text) and abs(float(text)) != float("inf")
    except ValueError:
        return False


def _cells(table: Table, name: str) -> list[str]:
    index = table[0].index(name)
    return [row[index] for row in table[1] if row[index]]


def _numeric(table: Table, name: str) -> bool:
    cells = _cells(table, name)
    return bool(cells) and all(_number(cell) for cell in cells)


def _shared(name: str, wanted: set[str]) -> int:
    return len(set(terms(name)) & wanted)


def _clock(table: Table, skip: set[str]) -> str:
    """The column that counts time: one whose name ends in a unit of time, or
    else one that only ever goes up."""
    from forge.discovery.tables import seconds

    numbers = [name for name in table[0] if name not in skip and _numeric(table, name)]
    for name in numbers:
        if seconds(name):
            return name
    for name in numbers:
        values = [float(cell) for cell in _cells(table, name)]
        if len(values) > 2 and all(b > a for a, b in zip(values, values[1:], strict=False)):
            return name
    return ""


def _outcome(table: Table, key: str, whole: set[str]) -> str:
    """The column of numbers the request names most, to judge by."""
    best = (0, "")
    for name in table[0]:
        if name == key or not _numeric(table, name):
            continue
        cells = _cells(table, name)
        if len(set(cells)) == len(cells) > 2 and name != key and _rising(cells):
            continue  # a counter, not an outcome
        score = _shared(name, whole)
        if score > best[0]:
            best = (score, name)
    return best[1]


def _rising(cells: list[str]) -> bool:
    values = [float(cell) for cell in cells]
    return all(b > a for a, b in zip(values, values[1:], strict=False))


def _draft(
    ident: str,
    ask: str,
    question: str,
    unit: str,
    steps: list[dict[str, Any]],
    prediction: dict[str, str],
    decide: dict[str, Any],
) -> dict[str, Any]:
    return {
        "language": LANGUAGE,
        "id": ident,
        "ask": ask,
        "question": question,
        "unit": unit,
        "steps": steps,
        "prediction": prediction,
        "decide": dict(decide),
        "controls": list(CONTROLS),
    }


def _curves(
    asks: list[str], found: dict[str, Table], deadline: float, limit: int
) -> list[dict[str, Any]]:
    whole = {word for ask in asks for word in terms(ask)}
    drafts: list[dict[str, Any]] = []
    done: set[tuple[str, str, str]] = set()
    for ask in asks:
        mine = terms(ask)
        for word in mine:
            _check_time(deadline)
            measure = _CUE.get(word)
            if measure is None:
                continue
            # The table that records the signal many times for each unit, and
            # the table that lists each unit once, share the unit's column.
            best: tuple[tuple[int, int, int], dict[str, str]] | None = None
            for series, table in found.items():
                for units, listed in found.items():
                    if units == series:
                        continue
                    for key in table[0]:
                        _check_time(deadline)
                        if key not in listed[0]:
                            continue
                        ids, once = _cells(table, key), _cells(listed, key)
                        if len(set(once)) != len(once) or len(ids) < 4 * max(1, len(set(ids))):
                            continue
                        along = _clock(table, {key})
                        outcome = _outcome(listed, key, set(mine)) or _outcome(listed, key, whole)
                        if not along or not outcome:
                            continue
                        for signal in table[0]:
                            if signal in (key, along) or not _numeric(table, signal):
                                continue
                            score = (
                                _shared(signal, set(mine) - {word}),
                                _shared(outcome, set(mine)),
                                _shared(signal, whole),
                            )
                            if score[0] and (best is None or score > best[0]):
                                best = (
                                    score,
                                    {
                                        "series": series,
                                        "units": units,
                                        "key": key,
                                        "along": along,
                                        "signal": signal,
                                        "outcome": outcome,
                                    },
                                )
            if best is None:
                continue
            got = best[1]
            if (got["series"], got["signal"], measure) in done:
                continue
            done.add((got["series"], got["signal"], measure))
            drafts.append(
                _draft(
                    f"curve-{len(drafts) + 1}",
                    ask,
                    f"Over the values of `{got['key']}`: does {measure} of `{got['signal']}` "
                    f"({PLAIN[measure]}) go with a lower or a higher `{got['outcome']}`?",
                    got["key"],
                    [
                        {
                            "op": "feature",
                            "as": "x",
                            "file": got["series"],
                            "signal": got["signal"],
                            "along": got["along"],
                            "measure": measure,
                        },
                        {
                            "op": "value",
                            "as": "y",
                            "file": got["units"],
                            "column": got["outcome"],
                            "reduce": "median",
                        },
                        {"op": "relate", "x": "x", "y": "y"},
                    ],
                    {
                        "direction": "either",
                        "text": "The two go together, one way or the other. Nothing in hand "
                        "says which way, so either counts; no relation counts against it.",
                    },
                    RELATE,
                )
            )
            if len(drafts) >= limit:
                return drafts
    return drafts


def blocks(table: Table, by: str, skip: set[str]) -> list[str]:
    """The columns that group the rows into blocks with one option each, where
    some block has more than one row. The coarsest comes first: plots inside
    two yards are two yards. Nothing is returned unless at least one such
    column has more blocks than options, so that a column that merely moves
    with the option (another name for it) does not start an experiment alone."""
    header, rows = table
    option = header.index(by)
    options = {row[option] for row in rows if row[option]}
    found = []
    for name in header:
        if name in skip or name == by:
            continue
        index = header.index(name)
        held: dict[str, set[str]] = {}
        size: dict[str, int] = {}
        for row in rows:
            if row[index] and row[option]:
                held.setdefault(row[index], set()).add(row[option])
                size[row[index]] = size.get(row[index], 0) + 1
        if (
            len(held) >= len(options)
            and all(len(mine) == 1 for mine in held.values())
            and any(count > 1 for count in size.values())
        ):
            found.append((len(held), name))
    if not any(count > len(options) for count, _ in found):
        return []
    return [name for _, name in sorted(found)]


def _measured(
    found: dict[str, Table], prior: list[dict[str, Any]], deadline: float
) -> list[dict[str, str]]:
    """The comparisons the table probes made, in their order, that can be
    counted once per block. These are what the advice rests on, so they are
    the ones to test: a comparison chosen afresh from the request's words can
    be a different one, and its verdict says nothing about the advice."""
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for m in prior:
        _check_time(deadline)
        key = (m.get("file", ""), m.get("by", ""), m.get("outcome", ""))
        if m.get("kind") != "compare" or not all(isinstance(part, str) for part in key):
            continue
        place, by, outcome = key
        if key in seen or place not in found:
            continue
        seen.add(key)
        table = found[place]
        if by not in table[0] or outcome not in table[0] or by == outcome:
            continue
        # The comparison only included rows with both a label and a
        # measurement. An incomplete row must not hide a repeated block.
        header, rows = table
        label, value = header.index(by), header.index(outcome)
        table = header, [r for r in rows if r[label] and _number(r[value])]
        cells = _cells(table, by)
        if not 2 <= len(set(cells)) <= MAX_OPTIONS or len(set(cells)) == len(cells):
            continue
        block = blocks(table, by, {outcome})
        if block:
            if len(out) >= MAX_DRAFTS:
                raise DraftLimit(
                    "Experiment drafting found too many repeated comparisons. "
                    "Narrow the sample or plan so every comparison can be checked."
                )
            out.append({"file": place, "by": by, "outcome": outcome, "block": block[0]})
    return out


def _blocked(
    asks: list[str], found: dict[str, Table], prior: list[dict[str, Any]], deadline: float
) -> list[dict[str, Any]]:
    whole = {word for ask in asks for word in terms(ask)}
    picks = _measured(found, prior, deadline)
    if picks:
        return [
            _per_block(asks, got, prior, "per-block" if not n else f"per-block-{n + 1}")
            for n, got in enumerate(picks)
        ]
    # Nothing was compared row by row: the comparison the request names most.
    best: tuple[tuple[int, int], dict[str, str]] | None = None
    for place, table in found.items():
        for by in table[0]:
            _check_time(deadline)
            cells = _cells(table, by)
            options = set(cells)
            if not 2 <= len(options) <= MAX_OPTIONS or len(options) == len(cells):
                continue
            named = _shared(by, whole) + len(set(terms(" ".join(options))) & whole)
            outcome = _outcome(table, by, whole)
            if not named or not outcome:
                continue
            block = blocks(table, by, {outcome})
            score = (named, _shared(outcome, whole))
            if block and (best is None or score > best[0]):
                best = (score, {"file": place, "by": by, "outcome": outcome, "block": block[0]})
    if best is None:
        return []
    return [_per_block(asks, best[1], prior, "per-block")]


def sentence(asks: list[str], by: str, outcome: str) -> str:
    """The sentence that asks for a choice, and names most of what is compared."""
    stems = set(terms(by)) | set(terms(outcome))
    return max(
        asks,
        key=lambda a: (
            bool(set(terms(a)) & stems),
            bool(set(a.casefold().split()) & CHOICE),
            len(set(terms(a)) & stems),
        ),
    )


def _per_block(
    asks: list[str], got: dict[str, str], prior: list[dict[str, Any]], ident: str
) -> dict[str, Any]:
    ask = sentence(asks, got["by"], got["outcome"])
    # What the rows said, when a probe has compared them: that is the prediction to test.
    seen = [
        m
        for m in prior
        if m.get("kind") == "compare"
        and (m.get("file"), m.get("by"), m.get("outcome"))
        == (got["file"], got["by"], got["outcome"])
        and m.get("enough")
        and m.get("apart")
        and not m.get("level")
    ]
    if seen:
        option = str(seen[-1]["lowest"])
        prediction = {
            "direction": "lower",
            "option": option,
            "text": f"Row by row `{option}` had the lower `{got['outcome']}`. If that is more "
            f"than rows of one `{got['block']}` resembling each other, it holds for whole "
            f"`{got['block']}`s too.",
        }
    else:
        prediction = {
            "direction": "either",
            "text": f"One option has the lower `{got['outcome']}` when each `{got['block']}` is "
            "counted once. No row-by-row result says which, so either counts.",
        }
    return _draft(
        ident,
        ask,
        f"Counting each `{got['block']}` once: does one option of `{got['by']}` have a "
        f"lower `{got['outcome']}` than the others?",
        got["block"],
        [
            {"op": "label", "as": "g", "file": got["file"], "column": got["by"]},
            {
                "op": "value",
                "as": "y",
                "file": got["file"],
                "column": got["outcome"],
                "reduce": "median",
            },
            {"op": "compare", "by": "g", "y": "y"},
        ],
        prediction,
        COMPARE,
    )


def draft(
    asks: list[str], files: dict[str, bytes], prior: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The experiments worth proposing for this request and this sample: at
    most ``MAX_DRAFTS``, and none when neither kind of question arises.
    ``prior`` is what the table probes measured."""
    deadline = time.monotonic() + DRAFT_SECONDS
    found = tables(files)
    _check_time(deadline)
    # The comparison comes first: it is the one that can undo a recommendation,
    # and must not be crowded out by the limit.
    results = _blocked(asks, found, prior, deadline)
    remaining = MAX_DRAFTS - len(results)
    if remaining:
        results.extend(_curves(asks, found, deadline, remaining))
    _check_time(deadline)
    return results


def _plain(text: Any) -> str:
    """A cell's value as one line that cannot be read as markup."""
    line = " ".join(
        "".join(c if c.isalnum() or c in " .,:;_-+/%()'#&=@" else "·" for c in str(text)).split()
    )
    return line[:80]


def explain(spec: dict[str, Any]) -> str:
    """The experiment in plain words, for a person who will not read the steps."""
    unit = spec["unit"]
    parts = []
    for step in spec["steps"]:
        if step["op"] == "feature":
            parts.append(
                f"For each `{unit}`, read `{step['signal']}` along `{step['along']}` in "
                f"`{step['file']}` and measure {PLAIN.get(step['measure'], step['measure'])} "
                f"({step['measure']}; the middle one when it happens several times)."
            )
        elif step["op"] == "value":
            parts.append(
                f"For each `{unit}`, take the {step.get('reduce', 'median')} `{step['column']}` "
                f"from `{step['file']}`."
            )
        elif step["op"] == "label":
            parts.append(f"For each `{unit}`, take its `{step['column']}` from `{step['file']}`.")
        elif step["op"] == "within":
            parts.append(
                f"Keep only the rows of `{step['file']}` where `{step['column']}` is between "
                f"{step['low']:g} and {step['high']:g}."
            )
        elif step["op"] == "among":
            values = ", ".join(f"`{_plain(value)}`" for value in step["values"][:6])
            if len(step["values"]) > 6:
                values += f" and {len(step['values']) - 6} more"
            parts.append(
                f"Keep only the rows of `{step['file']}` where `{step['column']}` is one of "
                f"{values}."
            )
        elif step["op"] == "relate":
            parts.append(
                "Then ask whether the two go together: when one is higher, is the other mostly "
                "higher too, or mostly lower (rank correlation, from -1 to 1)?"
            )
        else:
            parts.append(
                "Then pair every unit of one option with every unit of another and count how "
                "often the first is the lower."
            )
    return " ".join(parts)


def rule(spec: dict[str, Any]) -> str:
    """How it will be judged, fixed before it runs."""
    decide = spec["decide"]
    unit = spec["unit"]
    if spec["steps"][-1]["op"] == "relate":
        need = f"at least {decide['min_units']} values of `{unit}`"
        bar = f"a correlation of at least {decide['strength']:g} either way"
    else:
        need = f"at least {decide['min_units']} values of `{unit}` for each option"
        bar = f"the lower option lower in at least {decide['strength']:.0%} of the pairings"
    return (
        f"It counts only with {need}, {bar}, and fewer than {decide['chance']:.0%} of "
        f"{decide['shuffles']} shuffles doing as well. With fewer units it is inconclusive. "
        "Three controls run with it: an effect planted on purpose must be found; shuffled "
        "units give the share that chance alone reaches; and the factor must not move with "
        "the order of recording."
    )
