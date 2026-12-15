"""The validator: a second, separate reading of a generated experiment.

Whoever drafted the experiment (the generator here, a person, or one day a
model) is not trusted to have got it right. Before anything runs, this module
reads the draft on its own terms and lists everything that is wrong with it.
An experiment with a single problem is not run.

It shares nothing with the generator or the interpreter but the way words are
compared: it has its own list of what the language allows, reads the sample's
tables itself, and reaches its own view of what the request asks. Two things
are checked:

- *Is it safe and well formed?* Only the known fields, only steps from the
  closed list, only files of the sample named plainly, only columns that are
  there and of the right kind, numbers within bounds, nothing left over.
- *Does it answer what was asked, and can its result mean anything?* It names
  a sentence of the request. The columns it measures are ones the request
  names, and a measure of a curve is one that sentence asks about. It states a
  prediction, the rule it will be judged by and all three controls, before the
  run. And its units are not repeated samples: where every row of a block has
  the same option, the blocks are compared, not the rows.

The second language (``forge-experiment/2``) may keep only some rows of the
table it compares. That is where an answer could be chosen, so nothing about it
is taken on trust. The validator works out for itself which recorded columns
differ between the options and where the options overlap in each, and passes a
restriction only when it is exactly that: every differing column, no other, at
the bounds the data give, never the outcome, the options or the unit, and with
nothing still differing among the rows that are left.

This module reads text and returns text. It runs nothing.
"""

from __future__ import annotations

import bisect
import csv
import io
import json
import math
import re
from typing import Any

from forge.discovery.words import terms

LANGUAGE = "forge-experiment/1"
RESTRICTED = "forge-experiment/2"
TOP = ("language", "id", "ask", "question", "unit", "steps", "prediction", "decide", "controls")
STEPS: dict[str, tuple[str, ...]] = {
    "feature": ("op", "as", "file", "signal", "along", "measure"),
    "value": ("op", "as", "file", "column", "reduce"),
    "label": ("op", "as", "file", "column"),
    "relate": ("op", "x", "y"),
    "compare": ("op", "by", "y"),
}
# Steps that keep rows, in the second language only.
KEEPS: dict[str, tuple[str, ...]] = {
    "within": ("op", "file", "column", "low", "high"),
    "among": ("op", "file", "column", "values"),
}
MAX_KEEPS = 3
MAX_VALUES = 40
# When a recorded column counts as differing between two options: the share of
# pairings in which one is higher lies outside the first pair, a value's share
# of the rows differs by more than the second, or fewer than half of an
# option's rows lie where every option has rows.
EVEN = (0.3, 0.7)
SHARE = 0.25
LAST = ("relate", "compare")
MEASURES = ("fall_time", "rise_time", "hold_time", "peak")
REDUCES = ("median", "mean", "min", "max", "first", "last")
CONTROLS = {"planted", "shuffle", "order"}
DECIDE = ("min_units", "chance", "strength", "shuffles", "seed")
# The least a rule may ask for, so that a result can be told from chance.
LEAST = {"relate": 8, "compare": 4}
STRENGTH = {"relate": (0.3, 1.0), "compare": (0.75, 1.0)}
DIRECTIONS = {"relate": ("either", "positive", "negative"), "compare": ("either", "lower")}
MAX_SIZE = 4000
MAX_TEXT = 400
MAX_STEPS = 4
MAX_OPTIONS = 6
MAX_ROWS = 20000
# What a sentence has to say for a measure of a curve to be what it asks about.
ASKED: dict[str, str] = {
    "fall_time": "release released releasing decay decays fall falls falling drop drops taper",
    "rise_time": "ramp ramps rise rises rising onset attack application apply applied climb",
    "hold_time": "hold holds held dwell sustain sustained duration",
    "peak": "peak peaks maximum hardest strongest",
}
_ID = re.compile(r"[a-z][a-z0-9-]{0,39}")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,15}")
_PLACE = re.compile(r"[^/\\\x00-\x1f]+(/[^/\\\x00-\x1f]+)*")


def _read(data: bytes, tabs: bool) -> tuple[list[str], list[list[str]]] | None:
    try:
        reader = csv.reader(
            io.StringIO(data.decode("utf-8"), newline=""),
            delimiter="\t" if tabs else ",",
            strict=True,
        )
        header = [cell.strip() for cell in next(reader, [])]
        rows: list[list[str]] = []
        for row in reader:
            if any(cell.strip() for cell in row):
                if len(row) != len(header) or len(rows) >= MAX_ROWS:
                    return None
                rows.append([cell.strip() for cell in row])
    except (UnicodeDecodeError, csv.Error):
        return None
    if not header or not all(header) or len(set(header)) != len(header):
        return None
    return header, rows


def _numbers(rows: list[list[str]], index: int) -> bool:
    cells = [row[index] for row in rows if row[index]]
    if not cells:
        return False
    for cell in cells:
        try:
            if not math.isfinite(float(cell)):
                return False
        except ValueError:
            return False
    return True


# Characters that mean something to whatever shows the report.
_ACTIVE = re.compile(r"[`\[\]<>|*!\\\n\r]")


def _text(value: Any, limit: int = MAX_TEXT) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= limit
        and value.isprintable()
    )


def _finite(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _condition(cells: dict[str, list[str]]) -> dict[str, Any]:
    """One recorded column, by option: whether it differs between the options,
    and where they overlap (a range of numbers, or the values all of them have)."""
    filled = {name: [cell for cell in mine if cell] for name, mine in cells.items()}
    every = [cell for mine in filled.values() for cell in mine]
    out: dict[str, Any] = {"differs": False, "how": "", "low": None, "high": None, "common": []}
    if not every:
        return out
    if any(not mine for mine in filled.values()):
        out.update(differs=True, how="it is filled in for one option and empty for another")
        return out
    numbers = {name: [_finite(cell) for cell in mine] for name, mine in filled.items()}
    names = list(cells)
    if all(value is not None for mine in numbers.values() for value in mine):
        values = {name: [v for v in mine if v is not None] for name, mine in numbers.items()}
        low = out["low"] = max(min(mine) for mine in values.values())
        high = out["high"] = min(max(mine) for mine in values.values())
        for index, one in enumerate(names):
            for two in names[index + 1 :]:
                if not EVEN[0] <= _above(values[one], values[two]) <= EVEN[1]:
                    out.update(differs=True, how="it is higher for one option than for another")
        for name in names:
            inside = sum(1 for value in values[name] if low <= value <= high)
            if inside * 2 < len(cells[name]):
                out.update(differs=True, how="the options hardly overlap in it")
        empty = [1 - len(filled[name]) / len(cells[name]) for name in names]
        if max(empty) - min(empty) > SHARE:
            out.update(differs=True, how="it is empty more often for one option")
        return out
    if len(every) > 1 and len(set(every)) == len(every):
        return out  # one value per row: a name for the row, nothing to compare
    shares = {
        name: {v: mine.count(v) / len(mine) for v in set(mine)} for name, mine in cells.items()
    }
    for value in {cell for mine in cells.values() for cell in mine}:
        got = [shares[name].get(value, 0.0) for name in names]
        if max(got) - min(got) > SHARE:
            out.update(differs=True, how="a value is more common for one option")
    common = out["common"] = sorted(
        value for value in set(filled[names[0]]) if all(value in filled[name] for name in names)
    )
    for name in names:
        inside = sum(1 for cell in cells[name] if cell in common)
        if inside * 2 < len(cells[name]):
            out.update(differs=True, how="the options hardly share a value of it")
    return out


def _above(one: list[float], two: list[float]) -> float:
    """The share of pairings of a value of ``one`` with a value of ``two`` in
    which the first is the higher, a tie counting half. By sorting, not by
    looking at every pair: a long table must not make the validator slow."""
    ranked = sorted(two)
    above = sum(bisect.bisect_left(ranked, value) for value in one)
    level = sum(bisect.bisect_right(ranked, value) for value in one) - above
    return (above + level / 2) / (len(one) * len(two))


def _apart(rows: list[list[str]], option: int, index: int) -> bool:
    """Whether the options lie apart in a column of numbers: for two of them,
    one is the higher in most pairings of their rows."""
    cells = _by_option(rows, option, index)
    values = {
        name: [v for cell in mine if (v := _finite(cell)) is not None]
        for name, mine in cells.items()
    }
    if any(len(mine) != len(cells[name]) or not mine for name, mine in values.items()):
        return False
    names = list(values)
    return any(
        not EVEN[0] <= _above(values[one], values[two]) <= EVEN[1]
        for index_, one in enumerate(names)
        for two in names[index_ + 1 :]
    )


def _by_option(rows: list[list[str]], option: int, index: int) -> dict[str, list[str]]:
    cells: dict[str, list[str]] = {}
    for row in rows:
        cells.setdefault(row[option], []).append(row[index])
    return dict(sorted(cells.items()))


def _groups(rows: list[list[str]], option: int, index: int) -> bool:
    """Whether a column groups the rows into units: each of its values goes
    with one option, and some value has more than one row. Such a column is
    counted (it is a unit), not matched."""
    held: dict[str, set[str]] = {}
    size: dict[str, int] = {}
    for row in rows:
        if row[index]:
            held.setdefault(row[index], set()).add(row[option])
            size[row[index]] = size.get(row[index], 0) + 1
    options = {row[option] for row in rows}
    return (
        len(held) >= len(options) > 0
        and all(len(mine) == 1 for mine in held.values())
        and any(count > 1 for count in size.values())
    )


def _ordinal(rows: list[list[str]], index: int) -> bool:
    """Whether a column only restates the order of recording: a number in every
    row, strictly rising or strictly falling down the file. The order control
    tests whether an option moved with that order; it is not matched on."""
    values = [_finite(row[index]) for row in rows]
    if len(values) < 3 or any(value is None for value in values):
        return False
    steps = [b - a for a, b in zip(values, values[1:], strict=False)]  # type: ignore[operator]
    return all(step > 0 for step in steps) or all(step < 0 for step in steps)


def _number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int | float) and math.isfinite(value)


def _matched(
    spec: dict[str, Any],
    keeps: list[tuple[int, str, dict[str, Any]]],
    header: list[str],
    rows: list[list[str]],
    place: str,
    option_name: str,
    outcome_name: str,
) -> tuple[list[str], list[list[str]]]:
    """What is wrong with the rows a comparison keeps, and the rows it may use.

    Worked out from the table alone: which columns differ between the options,
    and where the options overlap in each. A restriction passes only when it is
    exactly that."""
    wrong: list[str] = []
    option, outcome = header.index(option_name), header.index(outcome_name)
    usable = [row for row in rows if row[option] and _finite(row[outcome]) is not None]
    fixed = {spec["unit"], option_name, outcome_name}
    others = [index for index, name in enumerate(header) if name not in fixed]
    ordinal = [index for index in others if _ordinal(usable, index)]
    free = [index for index in others if index not in ordinal]
    grouping = [index for index in free if _groups(usable, option, index)]
    open_columns = [index for index in free if index not in grouping]
    found = {header[i]: _condition(_by_option(usable, option, i)) for i in open_columns}
    for index in grouping:
        about = _condition(_by_option(usable, option, index))
        # Only a column of numbers: names have no order in which options could lie apart.
        if about["differs"] and all(
            _finite(row[index]) is not None for row in usable if row[index]
        ):
            # Another column that groups the rows and differs between the
            # options: a condition none of them share, and nothing to match on.
            wrong.append(
                f"`{header[index][:60]}` differs between the options ({about['how']}) and no "
                "value of it has rows of more than one option: there are no rows to match on"
            )
    seen: set[str] = set()
    kept = usable
    for number, file, step in keeps:
        where, name = f"step {number}", str(step["column"])
        if file != place:
            wrong.append(f"{where}: rows are kept in the table that is compared, and in no other")
            continue
        if name in seen:
            wrong.append(f"{where}: `{name[:60]}` is restricted once, not twice")
            continue
        seen.add(name)
        if name == outcome_name:
            wrong.append(
                f"{where}: `{name[:60]}` is what is compared: keeping rows by it would choose "
                "them by the answer"
            )
            continue
        if name == option_name:
            wrong.append(f"{where}: `{name[:60]}` holds the options: all of them are compared")
            continue
        if name in [header[i] for i in ordinal]:
            wrong.append(
                f"{where}: `{name[:60]}` only restates the order of recording, which the order "
                "control tests. It does not differ between the options in a way rows can be "
                "matched on: a restriction is not a way to pick rows"
            )
            continue
        if name == spec["unit"] or name not in found:
            wrong.append(
                f"{where}: `{name[:60]}` is the unit, or groups the rows into units: it is "
                "counted, not matched"
            )
            continue
        about = found[name]
        index = header.index(name)
        if not about["differs"]:
            wrong.append(
                f"{where}: `{name[:60]}` does not differ between the options, so there is "
                "nothing to match on: a restriction is not a way to pick rows"
            )
            continue
        if step["op"] == "within":
            low, high = about["low"], about["high"]
            if low is None or low > high:
                wrong.append(f"{where}: the options share no range of `{name[:60]}`")
                continue
            # Exactly: the interpreter keeps rows by the numbers in the step, and
            # rows sit on the bounds.
            if step["low"] != low or step["high"] != high:
                wrong.append(
                    f"{where}: the range of `{name[:60]}` that every option has rows in is "
                    f"{low:g} to {high:g}: a restriction keeps exactly that range and no other"
                )
                continue
            kept = [
                row for row in kept if (v := _finite(row[index])) is not None and low <= v <= high
            ]
        else:
            if about["low"] is not None or sorted(step["values"]) != about["common"]:
                shared = ", ".join(about["common"][:6]) or "none"
                wrong.append(
                    f"{where}: the values of `{name[:60]}` that every option has are {shared}: "
                    "a restriction keeps exactly those values and no other range"
                )
                continue
            allowed = set(about["common"])
            kept = [row for row in kept if row[index] in allowed]
    for name, about in found.items():
        if about["differs"] and name not in seen:
            wrong.append(
                f"`{name[:60]}` differs between the options and is not restricted "
                f"({about['how']}): a matched comparison keeps only the rows where every "
                "differing column is the same"
            )
    if wrong:
        return wrong, kept
    options = {row[option] for row in usable}
    if {row[option] for row in kept} != options:
        return ["no rows are kept for every option: nothing could be compared"], kept
    # A column that only restates the order of recording is not matched on, and
    # the unit is counted. But if the options lie apart in either among the rows
    # kept, they were recorded at different times, and the order control (which
    # asks for more than that before it fails) is not what excuses it.
    timed = [*ordinal, *([header.index(spec["unit"])] if spec["unit"] in header else [])]
    if spec["unit"] in header:
        # Whole units, or none of one: rows kept out of the middle of a unit
        # are a part of it, and what changes in the course of a unit would
        # then go with the option.
        unit = header.index(spec["unit"])
        taken = {id(row) for row in kept}
        inside = {row[unit] for row in kept if row[unit]}
        cut = {row[unit] for row in usable if id(row) not in taken and row[unit] in inside}
        if cut:
            wrong.append(
                f"the rows kept are only part of {len(cut)} of the {len(inside)} values of "
                f"`{spec['unit'][:60]}` they belong to: a comparison counts whole units, and "
                "what changes within one would go with the option"
            )
    for index in timed:
        if _apart(kept, option, index):
            wrong.append(
                f"among the rows kept, the options lie apart in the order of recording "
                f"(`{header[index][:60]}` is higher for one option than for another in most "
                "pairings): what changed meanwhile cannot be told from the option"
            )
    for index in open_columns:
        # Also a column that groups the rows kept without grouping them all: it
        # separates the options in there, and is a difference like any other.
        after = _condition(_by_option(kept, option, index))
        if after["differs"]:
            wrong.append(
                f"among the rows kept, `{header[index][:60]}` still differs between the options "
                f"({after['how']}): they are not yet alike"
            )
    return wrong, kept


def check(spec: Any, asks: list[str], files: dict[str, bytes]) -> list[str]:
    """Everything that is wrong with this experiment, for this request and this
    sample. An empty list means it may run."""
    if not isinstance(spec, dict):
        return ["the experiment is not an object"]
    wrong: list[str] = []
    try:
        if len(json.dumps(spec)) > MAX_SIZE:
            return [f"the experiment is too long (more than {MAX_SIZE} characters)"]
    except (TypeError, ValueError):
        return ["the experiment holds something that is not plain data"]
    if unknown := sorted(str(key)[:40] for key in set(spec) - set(TOP)):
        wrong.append(f"unknown field(s) {', '.join(unknown)}: an experiment has {', '.join(TOP)}")
    for key in TOP:
        if key not in spec:
            wrong.append(f"{key}: required")
    if wrong:
        return wrong
    restricted = spec["language"] == RESTRICTED
    if spec["language"] != LANGUAGE and not restricted:
        wrong.append(f"language: only {LANGUAGE} and {RESTRICTED} are read")
    allowed_steps = {**STEPS, **KEEPS} if restricted else STEPS
    most = MAX_STEPS + (MAX_KEEPS if restricted else 0)
    if not isinstance(spec["id"], str) or not _ID.fullmatch(spec["id"]):
        wrong.append("id: lower-case letters, digits and hyphens")
    for key in ("ask", "question", "unit"):
        if not _text(spec[key]):
            wrong.append(f"{key}: a line of text, not too long (at most {MAX_TEXT} characters)")
    if spec["ask"] not in asks:
        wrong.append("ask: the experiment must name a sentence of the request, word for word")

    # ---- the steps ---------------------------------------------------------------------
    steps = spec["steps"]
    if not isinstance(steps, list) or not 2 <= len(steps) <= most:
        return [*wrong, f"steps: a list of two to {most} steps"]
    tables: dict[str, tuple[list[str], list[list[str]]]] = {}
    made: dict[str, str] = {}
    used: list[tuple[str, str]] = []  # (file, column) that the experiment measures
    last_op = ""
    source: dict[str, tuple[str, str]] = {}
    keeps: list[tuple[int, str, dict[str, Any]]] = []
    for number, step in enumerate(steps, 1):
        where = f"step {number}"
        if not isinstance(step, dict) or step.get("op") not in allowed_steps:
            wrong.append(f"{where}: op must be one of {', '.join(allowed_steps)}")
            continue
        op = step["op"]
        if set(step) != set(allowed_steps[op]):
            wrong.append(f"{where}: a {op} step has exactly {', '.join(allowed_steps[op])}")
            continue
        if op in KEEPS:
            if number == len(steps):
                wrong.append(f"{where}: the last step, and only the last, relates or compares")
            place, name = step["file"], step["column"]
            parts = place.split("/") if isinstance(place, str) else []
            if (
                not isinstance(place, str)
                or not _PLACE.fullmatch(place)
                or ".." in parts
                or "." in parts
                or not place.casefold().endswith((".csv", ".tsv"))
            ):
                wrong.append(f"{where}: file must be a table inside the sample, named plainly")
                continue
            if place not in files:
                wrong.append(f"{where}: {place} is not in the sample")
                continue
            if place not in tables:
                read = _read(files[place], place.casefold().endswith(".tsv"))
                if read is None:
                    wrong.append(f"{where}: {place} is not readable as a table")
                    continue
                tables[place] = read
            if not isinstance(name, str) or name not in tables[place][0]:
                wrong.append(f"{where}: {place} has no column `{str(name)[:60]}`")
                continue
            if _ACTIVE.search(name) or _ACTIVE.search(place):
                wrong.append(
                    f"{where}: a file and a column are named in plain characters only (none of "
                    "` [ ] < > | * ! \\), so that the report shows them as they are"
                )
                continue
            if op == "within":
                if not _number(step["low"]) or not _number(step["high"]):
                    wrong.append(f"{where}: low and high are numbers")
                    continue
                if step["low"] > step["high"]:
                    wrong.append(f"{where}: low is not above high")
                    continue
            else:
                values = step["values"]
                if (
                    not isinstance(values, list)
                    or not 1 <= len(values) <= MAX_VALUES
                    or not all(_text(value, 200) for value in values)
                    or len(set(values)) != len(values)
                ):
                    wrong.append(f"{where}: values: a list of one to {MAX_VALUES} different texts")
                elif any(_ACTIVE.search(value) for value in values):
                    # A value is shown to a person, like a name: nothing in it may be markup.
                    wrong.append(f"{where}: values: plain texts, with no markup characters")
                    continue
            if len(keeps) >= MAX_KEEPS:
                wrong.append(f"{where}: at most {MAX_KEEPS} restrictions")
                continue
            if f"`{name}`" not in str(spec["question"]):
                wrong.append("the stated question must identify each restricted column")
            keeps.append((number, place, step))
            continue
        if (op in LAST) != (number == len(steps)):
            wrong.append(f"{where}: the last step, and only the last, relates or compares")
        if op in LAST:
            last_op = op
            first = step["x"] if op == "relate" else step["by"]
            kinds = ("label" if op == "compare" else "number", "number")
            for name, kind in zip((first, step["y"]), kinds, strict=True):
                if made.get(name) is None:
                    wrong.append(f"{where}: `{str(name)[:40]}` is not defined by an earlier step")
                elif made[name] != kind:
                    wrong.append(f"{where}: `{name}` is a {made[name]}, and a {kind} is needed")
            if first in source and step["y"] in source:
                left, right = source[first], source[step["y"]]
                if (
                    left[0] != right[0]
                    and left[1] == right[1]
                    and tables[left[0]] == tables[right[0]]
                ):
                    wrong.append(f"{where}: both operands use copies of the same column")
            if first == step["y"] or (
                first in source and source.get(first) == source.get(step["y"])
            ):
                wrong.append(
                    f"{where}: it relates a thing to itself (both sides read the same column), "
                    "which shows nothing"
                )
            continue
        if not isinstance(step["as"], str) or not _NAME.fullmatch(step["as"]) or step["as"] in made:
            wrong.append(f"{where}: as: a short new name")
            continue
        made[step["as"]] = "label" if op == "label" else "number"
        place = step["file"]
        parts = place.split("/") if isinstance(place, str) else []
        if (
            not isinstance(place, str)
            or not _PLACE.fullmatch(place)
            or ".." in parts
            or "." in parts
            or not place.casefold().endswith((".csv", ".tsv"))
        ):
            wrong.append(f"{where}: file must be a table inside the sample, named plainly")
            continue
        if place not in files:
            wrong.append(f"{where}: {place} is not in the sample")
            continue
        if place not in tables:
            read = _read(files[place], place.casefold().endswith(".tsv"))
            if read is None:
                wrong.append(f"{where}: {place} is not readable as a table")
                continue
            tables[place] = read
        header, rows = tables[place]
        columns = {"feature": ("signal", "along"), "value": ("column",), "label": ("column",)}[op]
        source[step["as"]] = (place, str(step[columns[0]]))
        for name in (place, spec["unit"], *(step[key] for key in columns)):
            if isinstance(name, str) and _ACTIVE.search(name):
                wrong.append(
                    f"{where}: a file and a column are named in plain characters only (none of "
                    "` [ ] < > | * ! \\), so that the report shows them as they are"
                )
                break
        for key in (*columns, "unit"):
            name = spec["unit"] if key == "unit" else step[key]
            if not isinstance(name, str) or name not in header:
                wrong.append(f"{where}: {place} has no column `{str(name)[:60]}`")
            elif key != "unit" and op != "label" and not _numbers(rows, header.index(name)):
                wrong.append(f"{where}: `{name}` is not a column of numbers")
        if op == "feature":
            if not (set(terms(str(step["signal"]))) & set(terms(str(spec["ask"])))):
                wrong.append(f"{where}: the sentence does not name this signal")
            if step["measure"] not in MEASURES:
                wrong.append(f"{where}: measure must be one of {', '.join(MEASURES)}")
            else:
                asked = set(terms(ASKED[step["measure"]])) & set(terms(str(spec["ask"])))
                if not asked:
                    wrong.append(
                        f"{where}: the sentence it names does not ask about {step['measure']}"
                    )
            used.append((place, str(step["signal"])))
        elif op == "value":
            if step["reduce"] not in REDUCES:
                wrong.append(f"{where}: reduce must be one of {', '.join(REDUCES)}")
            used.append((place, str(step["column"])))
        else:
            used.append((place, str(step["column"])))
    if last_op == "" and not any("last step" in problem for problem in wrong):
        wrong.append("steps: the last step relates or compares")
    final = steps[-1] if isinstance(steps[-1], dict) else {}
    for name in made:
        if name not in (final.get("x"), final.get("by"), final.get("y")):
            wrong.append(f"steps: `{name}` is not used by the last step: every step is used")

    # ---- does it measure what was asked? -----------------------------------------------
    whole = {word for ask in asks for word in terms(ask)}
    sentence = set(terms(str(spec["ask"])))
    anchored = False
    for place, name in used:
        if f"`{name}`" not in str(spec["question"]):
            wrong.append("the stated question must identify each measured column")
        named = set(terms(name))
        if place in tables and name in tables[place][0]:
            index = tables[place][0].index(name)
            values = {row[index] for row in tables[place][1] if row[index]}
            if len(values) <= MAX_OPTIONS:
                named |= set(terms(" ".join(values)))
        anchored |= bool(named & sentence)
        if not named & whole:
            wrong.append(
                f"the request does not name `{name[:60]}`: measuring it answers nothing asked"
            )

    if last_op == "compare" and not anchored:
        wrong.append("the chosen sentence names neither side of this comparison")
    if keeps and last_op != "compare":
        wrong.append(
            "a restriction goes with a comparison of options: rows are kept so that the options "
            "can be compared alike, and for nothing else"
        )
    # ---- the prediction, the rule and the controls, all before the run --------------------
    prediction = spec["prediction"]
    allowed = DIRECTIONS.get(last_op, ())
    if not isinstance(prediction, dict) or not _text(prediction.get("text")):
        wrong.append("prediction: required, in words, before the run")
    elif set(prediction) - {"direction", "text", "option"}:
        wrong.append("prediction: it has direction, text and (for a comparison) option")
    elif last_op and prediction.get("direction") not in allowed:
        wrong.append(f"prediction: direction must be one of {', '.join(allowed)}")
    elif prediction.get("direction") == "lower" and not _text(prediction.get("option"), 80):
        wrong.append("prediction: direction lower needs the option that is predicted to be lower")
    elif prediction.get("direction") != "lower" and "option" in prediction:
        wrong.append("prediction: only direction lower names an option")
    decide = spec["decide"]
    if not isinstance(decide, dict) or set(decide) != set(DECIDE):
        wrong.append(f"decide: the rule has exactly {', '.join(DECIDE)}")
    elif last_op:
        low, high = STRENGTH[last_op]

        def whole_number(key: str, least: int, most: int) -> None:
            value = decide[key]
            if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= most:
                wrong.append(f"decide: {key} must be a whole number from {least} to {most}")

        def fraction(key: str, least: float, most: float) -> None:
            value = decide[key]
            ok = not isinstance(value, bool) and isinstance(value, int | float)
            if not ok or not least <= value <= most or value <= 0:
                wrong.append(f"decide: {key} must be a number from {least:g} to {most:g}")

        whole_number("min_units", LEAST[last_op], 500)
        whole_number("shuffles", 200, 2000)
        whole_number("seed", 0, 2**31)
        fraction("chance", 0.0, 0.05)
        fraction("strength", low, high)
    controls = spec["controls"]
    if not isinstance(controls, list) or len(controls) != 3 or set(map(str, controls)) != CONTROLS:
        wrong.append(f"controls: all of {', '.join(sorted(CONTROLS))}, each once")

    # ---- which rows may be compared? (the second language) --------------------------------
    kept_rows: list[list[str]] | None = None
    if restricted and last_op == "compare" and not wrong:
        label = next(step for step in steps if step["op"] == "label")
        judged = next((step for step in steps if step["op"] == "value"), None)
        if judged is None:
            if keeps:
                wrong.append("rows are kept only where a column of values is compared")
        elif label["file"] != judged["file"]:
            wrong.append("a matched comparison reads its options and its outcome from one table")
        else:
            header, rows = tables[label["file"]]
            found, kept_rows = _matched(
                spec, keeps, header, rows, label["file"], label["column"], judged["column"]
            )
            wrong += found

    # ---- are the units repeated samples of something larger? ----------------------------
    if last_op == "compare" and not wrong:
        label = next(step for step in steps if step["op"] == "label")
        header, rows = tables[label["file"]]
        if kept_rows is not None:
            rows = kept_rows
        unit, option = header.index(spec["unit"]), header.index(label["column"])
        options = {row[option] for row in rows if row[option]}
        said = spec["prediction"].get("option")
        if said is not None and str(said)[:80] not in {name[:80] for name in options}:
            wrong.append(
                f"prediction: `{str(said)[:60]}` is not one of the options in `{label['column']}`"
            )
        measured = {name for _, name in used}
        for index, name in enumerate(header):
            if index in (unit, option) or name in measured:
                continue
            held: dict[str, set[str]] = {}
            size: dict[str, int] = {}
            inside: dict[str, set[str]] = {}
            for row in rows:
                if row[index] and row[option]:
                    held.setdefault(row[index], set()).add(row[option])
                    size[row[index]] = size.get(row[index], 0) + 1
                    inside.setdefault(row[index], set()).add(row[unit])
            one_option = all(len(mine) == 1 for mine in held.values())
            repeated = any(count > 1 for count in size.values())
            finer = any(len(units) > 1 for units in inside.values())
            # As many blocks as options is the worst case, not an exception:
            # one block for each option is one observation of each.
            if len(held) >= len(options) and one_option and repeated and finer:
                wrong.append(
                    f"the rows of one `{name}` all have the same `{label['column']}`, so values "
                    f"of `{spec['unit']}` within it are repeated samples of one thing: compare "
                    f"per `{name}`"
                )
    if last_op in ("relate", "compare") and not wrong:
        place, outcome = source[final["y"]]
        header, rows = tables[place]
        excluded = {spec["unit"]}
        if last_op == "compare":
            excluded.add(source[final["by"]][1])
        # An outcome can be named in an earlier sentence. It cannot
        # displace a numeric outcome named by this very question.
        if not set(terms(outcome)) & sentence and any(
            name not in excluded and set(terms(name)) & sentence and _numbers(rows, i)
            for i, name in enumerate(header)
        ):
            wrong.append("the measured outcome does not match the question's own numeric field")

    return wrong
