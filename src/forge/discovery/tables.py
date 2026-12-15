"""Measurements on tables of records: what is there, how often, and how two
options compare.

These are the looks behind the ``table.*`` probes. They read CSV files in the
disposable copy of a sample and return numbers with what the numbers rest on:
how many rows, how wide the spread. They know nothing about what the columns
mean. An argument is the name of a file inside the sample or of a column, and
is only ever used to find that file or that column.

Three questions are answered:

- ``survey``: which tables are there, and what does each column hold?
- ``rate``: how far apart are the rows along a column that counts time?
- ``compare``: for the options in one column, how does another column differ,
  and does anything else that was recorded differ along with the option? With
  ``matched`` only the rows where those other columns agree are compared.

A comparison is an association in the rows that were recorded. Whether one
option is better than another is not something a table can say.
"""

from __future__ import annotations

import bisect
import csv
import math
import re
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

TABLES = (".csv", ".tsv")
MAX_ROWS = 20000
MAX_COLUMNS = 60
MAX_TABLES = 20
MAX_OPTIONS = 6
MAX_VALUE = 80
# Fewer rows than this for an option say nothing about it.
MIN_ROWS = 5
# Of all pairings of a row of one option with a row of another, the share in
# which the first is higher. Half means no difference. A condition counts as
# differing outside the first band, an outcome as clearly apart outside the second.
SAME = (0.3, 0.7)
APART = (0.1, 0.9)
# A text column differs when a value's share differs by more than this.
SHARE = 0.25
REGULAR = 0.2
# A unit of time at the end of a column's name: "time_s", "elapsed (ms)".
_UNIT = re.compile(
    r"(?:[_\s]|[(\[])(us|ms|msec|milliseconds?|s|sec|secs|seconds?|min|minutes?|h|hours?)[)\]]?$",
    re.IGNORECASE,
)
_SECONDS = {"u": 1e-6, "ms": 1e-3, "mi": 60.0, "h": 3600.0, "s": 1.0}


class Blocked(Exception):
    """The look could not be taken. This is neither a pass nor a failure."""


def seconds(column: str) -> tuple[str, float] | None:
    """The unit of time a column's name carries, and its length in seconds."""
    found = _UNIT.search(column)
    if not found:
        return None
    unit = found.group(1).casefold()
    for start in ("us", "ms", "mil", "min", "h", "s"):
        if unit.startswith(start):
            key = (
                "ms"
                if start == "mil"
                else "mi"
                if start == "min"
                else "u"
                if start == "us"
                else start
            )
            return unit, _SECONDS[key]
    return None


def number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def place(sample: Path, name: str) -> Path:
    """The file called ``name`` inside the sample, and nothing outside it."""
    path = (sample / name).resolve()
    if not path.is_relative_to(sample.resolve()) or not path.is_file():
        raise Blocked(f"the sample has no file {name}")
    return path


def load(path: Path) -> tuple[list[str], list[list[str]]]:
    """The header and the rows, or why this is not a table."""
    rows: list[list[str]] = []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle, delimiter="\t" if path.suffix == ".tsv" else ",", strict=True)
        try:
            header = [cell.strip() for cell in next(reader, [])]
            if not header or any(not cell for cell in header):
                raise ValueError(f"{path.name}: no header row, or a column without a name")
            if len(header) > MAX_COLUMNS or len(set(header)) != len(header):
                raise ValueError(f"{path.name}: too many columns, or two with the same name")
            for row in reader:
                if not any(cell.strip() for cell in row):
                    continue
                if len(row) != len(header):
                    raise ValueError(
                        f"{path.name}: row {reader.line_num} has {len(row)} fields, the header "
                        f"has {len(header)}"
                    )
                if len(rows) >= MAX_ROWS:
                    raise ValueError(f"{path.name}: more than {MAX_ROWS} rows")
                rows.append([cell.strip() for cell in row])
        except (csv.Error, UnicodeDecodeError) as exc:
            raise ValueError(f"{path.name}: not readable as a table ({exc})") from exc
    return header, rows


def column(header: list[str], name: str, where: str) -> int:
    if name not in header:
        raise ValueError(f"{where} has no column {name!r}")
    return header.index(name)


def describe(name: str, cells: list[str]) -> dict[str, Any]:
    filled = [cell for cell in cells if cell]
    numbers = [number(cell) for cell in filled]
    numeric = bool(filled) and all(n is not None for n in numbers)
    distinct = list(dict.fromkeys(filled))
    unit = seconds(name)
    out: dict[str, Any] = {
        "name": name,
        "kind": "number" if numeric else "text" if filled else "empty",
        "filled": len(filled),
        "missing": len(cells) - len(filled),
        "distinct": len(distinct),
        "unique": len(filled) > 1 and len(distinct) == len(filled),
        "values": [v[:MAX_VALUE] for v in sorted(distinct)] if len(distinct) <= MAX_OPTIONS else [],
        "unit": unit[0] if unit else "",
        "rising": False,
    }
    if numeric:
        values = [n for n in numbers if n is not None]
        out["rising"] = len(values) > 2 and all(
            b > a for a, b in zip(values, values[1:], strict=False)
        )
        out["low"], out["high"] = min(values), max(values)
    return out


def survey(sample: Path, args: dict[str, Any]) -> dict[str, Any]:
    tables: list[dict[str, Any]] = []
    other: list[str] = []
    for path in sorted(p for p in sample.rglob("*") if p.is_file()):
        name = path.relative_to(sample).as_posix()
        if path.suffix.casefold() not in TABLES or len(tables) >= MAX_TABLES:
            other.append(name)
            continue
        try:
            header, rows = load(path)
        except ValueError as exc:
            tables.append({"file": name, "rows": 0, "columns": [], "error": str(exc)[:200]})
            continue
        columns = [describe(h, [row[i] for row in rows]) for i, h in enumerate(header)]
        tables.append({"file": name, "rows": len(rows), "columns": columns, "error": ""})
    good = sum(1 for t in tables if not t["error"])
    note = f"{good} table{'' if good == 1 else 's'}"
    if len(tables) > good:
        note += f", {len(tables) - good} not readable"
    if other:
        note += f", {len(other)} other file{'' if len(other) == 1 else 's'} not read"
    return {"measure": {"kind": "survey", "tables": tables, "other": other[:50]}, "note": note}


def rate(sample: Path, args: dict[str, Any]) -> dict[str, Any]:
    header, rows = load(place(sample, args["file"]))
    index = column(header, args["column"], args["file"])
    values = [number(row[index]) for row in rows if row[index]]
    if any(v is None for v in values):
        raise ValueError(f"{args['column']} is not a column of numbers")
    steps = [
        b - a for a, b in zip(values, values[1:], strict=False) if a is not None and b is not None
    ]
    measure: dict[str, Any] = {
        "kind": "rate",
        "file": args["file"],
        "column": args["column"],
        "rows": len(values),
        "step": None,
        "unit": "",
        "per_second": None,
        "regular": None,
    }
    if len(steps) < 2:
        return {"measure": measure, "note": "too few rows to say how far apart they are"}
    if any(step <= 0 for step in steps):
        raise ValueError(f"{args['column']} does not only go up: it does not count time")
    step = statistics.median(steps)
    measure["step"] = step
    measure["regular"] = round(
        sum(1 for s in steps if abs(s - step) <= REGULAR * step) / len(steps), 3
    )
    unit = seconds(args["column"])
    if unit is None:
        note = f"a row every {step:g}, and the column's name gives no unit of time"
    else:
        measure["unit"] = unit[0]
        measure["per_second"] = 1 / (step * unit[1])
        note = f"a row every {step:g} {unit[0]}: about {measure['per_second']:.3g} per second"
    return {"measure": measure, "note": note}


def above(a: list[float], b: list[float]) -> tuple[int, int]:
    """Of all pairings of one of ``a`` with one of ``b``: in how many a is
    higher, and in how many the two are equal."""
    ordered = sorted(b)
    wins = ties = 0
    for value in a:
        below = bisect.bisect_left(ordered, value)
        wins += below
        ties += bisect.bisect_right(ordered, value) - below
    return wins, ties


def higher(a: list[float], b: list[float]) -> float:
    """The share of the pairings in which a is higher. A tie counts half, so
    that two options with the same values come out at a half."""
    wins, ties = above(a, b)
    return (wins + ties / 2) / (len(a) * len(b))


def _conditions(
    header: list[str], rows: list[list[str]], groups: dict[str, list[int]], skip: set[int]
) -> list[dict[str, Any]]:
    """Every other column: does it take different values for different options?

    A column of numbers differs when, for two options, one is higher in most
    pairings of their rows. Any other column differs when a value's share of
    the rows differs between two options. A column that is filled in for one
    option and empty for another differs too: what was not recorded for an
    option cannot be shown to be the same. So does a column of numbers in which
    most rows of an option lie outside the range that every option has rows in:
    the same middle is not the same conditions.
    """
    found = []
    names = list(groups)
    for index, name in enumerate(header):
        if index in skip:
            continue
        cells = {n: [rows[r][index] for r in rs] for n, rs in groups.items()}
        about = describe(name, [cell for mine in cells.values() for cell in mine])
        entry: dict[str, Any] = {"column": name, "kind": about["kind"], "differs": False, "how": ""}
        filled = {n: [cell for cell in mine if cell] for n, mine in cells.items()}
        without = [n for n in names if not filled[n]]
        if about["kind"] == "empty":
            entry["how"] = "empty: it cannot be compared"
            entry["kind"] = "label"
        elif without:
            have = next(n for n in names if filled[n])
            entry.update(
                differs=True,
                how=f"filled in for {have} and empty for {without[0]}",
                low=None,
                high=None,
                common=[],
            )
        elif about["kind"] == "text" and about["unique"]:
            entry["how"] = "one value per row: it cannot be compared"
            entry["kind"] = "label"
        elif about["kind"] == "number":
            values = {n: [float(cell) for cell in mine] for n, mine in filled.items()}
            for i, one in enumerate(names):
                for two in names[i + 1 :]:
                    share = higher(values[one], values[two])
                    if not SAME[0] <= share <= SAME[1] and not entry["differs"]:
                        top, low = (one, two) if share > 0.5 else (two, one)
                        pairs = len(values[one]) * len(values[two])
                        won = above(values[top], values[low])[0]
                        entry["differs"] = True
                        entry["how"] = (
                            f"higher for {top} than for {low} in {won} of {pairs} pairings"
                        )
            # The range that every option has rows in.
            floor = entry["low"] = max(min(mine) for mine in values.values())
            ceiling = entry["high"] = min(max(mine) for mine in values.values())
            # A row that does not say what the condition was is not inside it.
            for one in names:
                inside = sum(1 for value in values[one] if floor <= value <= ceiling)
                if not entry["differs"] and inside * 2 < len(cells[one]):
                    entry["differs"] = True
                    entry["how"] = (
                        f"{inside} of the {len(cells[one])} rows for {one} lie in the range "
                        f"that every option has rows in ({floor:g} to {ceiling:g})"
                    )
            empty = [1 - len(filled[n]) / len(cells[n]) for n in names]
            if not entry["differs"] and max(empty) - min(empty) > SHARE:
                most, least = names[empty.index(max(empty))], names[empty.index(min(empty))]
                entry["differs"] = True
                entry["how"] = (
                    f"empty in {max(empty):.0%} of the rows for {most} and {min(empty):.0%} "
                    f"for {least}"
                )
        else:
            counts = {n: Counter(mine) for n, mine in cells.items()}
            for value in dict.fromkeys(cell for mine in cells.values() for cell in mine):
                got = [counts[n][value] / len(cells[n]) for n in names]
                if max(got) - min(got) > SHARE:
                    most, least = names[got.index(max(got))], names[got.index(min(got))]
                    shown = repr(value[:MAX_VALUE]) if value else "an empty cell"
                    entry["differs"] = True
                    entry["how"] = (
                        f"{shown} in {max(got):.0%} of the rows for {most} and {min(got):.0%} "
                        f"for {least}"
                    )
                    break
            # What was not recorded is not a value that two options share.
            common = entry["common"] = sorted(
                value
                for value in counts[names[0]]
                if value and all(counts[n][value] for n in names)
            )
            for one in names:
                inside = sum(counts[one][value] for value in common)
                if not entry["differs"] and inside * 2 < len(cells[one]):
                    entry["differs"] = True
                    entry["how"] = (
                        f"{inside} of the {len(cells[one])} rows for {one} have a value that "
                        "every option has"
                    )
        found.append(entry)
    return found


def compare(sample: Path, args: dict[str, Any]) -> dict[str, Any]:
    header, rows = load(place(sample, args["file"]))
    by = column(header, args["by"], args["file"])
    outcome = column(header, args["outcome"], args["file"])
    if by == outcome:
        raise ValueError("the options and the outcome are the same column")
    usable = [i for i, row in enumerate(rows) if row[by] and number(row[outcome]) is not None]
    groups: dict[str, list[int]] = {}
    for index in usable:
        groups.setdefault(rows[index][by], []).append(index)
    if len(groups) < 2:
        raise Blocked(
            f"{args['by']} takes fewer than two values in the rows that have {args['outcome']}"
        )
    if len(groups) > MAX_OPTIONS:
        raise ValueError(f"{args['by']} takes more than {MAX_OPTIONS} values: not a few options")
    groups = dict(sorted(groups.items()))
    skip = {by, outcome}
    conditions = _conditions(header, rows, groups, skip)
    matched_on: list[str] = []
    if args.get("matched"):
        for entry in [c for c in conditions if c["differs"]]:
            index = header.index(entry["column"])
            matched_on.append(entry["column"])
            # Keep the rows inside what every option has: the shared range of a
            # column of numbers, the shared values of any other.
            kept: dict[str, list[int]] = {}
            for name, rs in groups.items():
                shared = set(entry.get("common", []))
                if entry.get("low") is None:
                    kept[name] = [r for r in rs if rows[r][index] in shared]
                else:
                    kept[name] = [
                        r
                        for r in rs
                        if (v := number(rows[r][index])) is not None
                        and entry["low"] <= v <= entry["high"]
                    ]
            groups = kept
        if any(not rs for rs in groups.values()):
            raise Blocked(
                f"no rows where {', '.join(matched_on)} "
                f"{'is' if len(matched_on) == 1 else 'are'} the same for every option of "
                f"{args['by']}"
            )
        # What still differs among the rows that were kept.
        conditions = _conditions(header, rows, groups, skip)
    stats: list[dict[str, Any]] = []
    outcomes: list[list[float]] = []
    for name, rs in groups.items():
        values = [v for r in rs if (v := number(rows[r][outcome])) is not None]
        outcomes.append(values)
        stats.append(
            {"name": name[:MAX_VALUE], "rows": len(values), "median": statistics.median(values)}
        )
    if len({s["name"] for s in stats}) != len(stats):
        raise ValueError(
            f"two options of {args['by']} share their first {MAX_VALUE} characters: they cannot "
            "be told apart in a report"
        )
    order = sorted(range(len(stats)), key=lambda i: stats[i]["median"])
    lowest, highest = stats[order[0]], stats[order[-1]]
    # In how many pairings of a row of the lowest option with a row of another
    # the lowest is really lower. A tie is not a pairing it wins.
    wins = [above(outcomes[i], outcomes[order[0]])[0] for i in order[1:]]
    shares = [
        won / (lowest["rows"] * stats[i]["rows"]) for won, i in zip(wins, order[1:], strict=True)
    ]
    # The pairings that are reported are against the option nearest to the lowest.
    close = min(range(len(shares)), key=lambda i: shares[i])
    nearest = stats[order[1 + close]]
    pairs = lowest["rows"] * nearest["rows"]
    enough = all(s["rows"] >= MIN_ROWS for s in stats)
    differing = [c["column"] for c in conditions if c["differs"]]
    measure = {
        "kind": "compare",
        "file": args["file"],
        "outcome": args["outcome"],
        "by": args["by"],
        "rows": len(usable),
        "kept": sum(s["rows"] for s in stats),
        "matched": bool(args.get("matched")),
        "matched_on": matched_on,
        "groups": stats,
        "lowest": lowest["name"],
        "highest": highest["name"],
        # Clearly apart only when the lowest is apart from every other option.
        "apart": enough and min(shares) >= APART[1],
        "pairs": pairs,
        "pairs_lower": wins[close],
        # No option is the lower one when the medians are the same.
        "level": lowest["median"] == highest["median"],
        "nearest": nearest["name"],
        "enough": enough,
        "min_rows": MIN_ROWS,
        "conditions": conditions,
        "differing": differing,
    }
    note = f"{len(stats)} options, {measure['kept']} of {len(usable)} rows"
    if not enough:
        note += f"; too few rows (at least {MIN_ROWS} for each option are needed)"
    elif differing:
        note += f"; {', '.join(differing)} differ{'s' if len(differing) == 1 else ''} between them"
    else:
        note += "; nothing else that was recorded differs between them"
    return {"measure": measure, "note": note}
