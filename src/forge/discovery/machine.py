"""The interpreter of a generated experiment: a closed list of steps on tables.

This file runs on its own, inside the cell (``cell``): it is copied next to a
disposable copy of the sample and started with nothing else in reach. It
imports only what a bare interpreter has. An experiment is data, not a
program: a few steps from a fixed list, each naming a file inside the sample
and columns in it. There is no step that runs anything, reads anything else,
or takes an expression.

    forge-experiment/1

    unit      the column whose values are the things compared (one row group
              each): they are taken in the order in which they were recorded
    steps     value    one number for each unit: a column of a table, reduced
              label    the option each unit has (the same in all its rows)
              feature  one number for each unit from a curve: a signal read
                       along a column that counts time, cut into episodes (the
                       stretches where the signal is up), and for each the
                       fall_time, rise_time or hold_time, or the peak
              relate   do two numbers go together over the units? (rank
                       correlation)
              compare  is the number lower for one option than for the
                       others? (the share of pairings of two units)
    controls  planted  the same analysis with an effect put in on purpose: it
                       must be found, or this sample could not show one
              shuffle  the same analysis on many shuffles of the units, from a
                       fixed seed: the share that do as well as what was seen
              order    the same analysis against the order of recording: a
                       factor that moved with it cannot be told apart from
                       whatever else changed meanwhile

    forge-experiment/2

    The same, with two more steps that keep rows of a table and do nothing
    else. They go with a comparison of options: what is compared is then only
    the rows that every option can be compared in.

              within   keep the rows in which a column of numbers lies between
                       two bounds (both included)
              among    keep the rows in which a column has one of the listed
                       values

It measures and reports numbers. It does not judge them: the rule for that was
fixed in the experiment before it ran, and is applied outside (``lab``).
"""

from __future__ import annotations

import csv
import json
import math
import os
import sys
from collections.abc import Callable
from typing import Any

Table = tuple[list[str], list[list[str]]]
Samples = list[tuple[float, float]]

LANGUAGE = "forge-experiment/1"
RESTRICTED = "forge-experiment/2"
LANGUAGES = (LANGUAGE, RESTRICTED)
KEEPS = ("within", "among")
MAX_KEEPS = 3
MAX_VALUES = 40
MAX_ROWS = 20000
MAX_COLUMNS = 60
MAX_UNITS = 500
MAX_OPTIONS = 6
MAX_SHUFFLES = 2000
MAX_STEPS = 4
MIN_SAMPLES = 4
MIN_EPISODE = 3
# A signal is "up" above this share of the way from its lowest to its highest value.
UP = 0.1
MEASURES = ("fall_time", "rise_time", "hold_time", "peak")
REDUCES = ("median", "mean", "min", "max", "first", "last")


class Problem(Exception):
    """The experiment cannot be carried out on this data. A result, not a crash."""


def number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def tidy(value: float) -> float:
    """A measured number without the last digits that arithmetic made up: two
    units that differ only there are equal."""
    return float(f"{value:.10g}")


def median(values: list[float]) -> float:
    ordered = sorted(values)
    half = len(ordered) // 2
    return ordered[half] if len(ordered) % 2 else (ordered[half - 1] + ordered[half]) / 2


def load(folder: str, name: str) -> Table:
    """The header and the rows of one table inside the sample."""
    parts = name.split("/")
    if not name or name.startswith("/") or "\\" in name or ".." in parts or "." in parts:
        raise Problem("a file is not a place inside the sample")
    path = os.path.join(folder, *parts)
    if not os.path.isfile(path):
        raise Problem("the sample has no file " + name)
    rows: list[list[str]] = []
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle, delimiter="\t" if name.endswith(".tsv") else ",", strict=True)
        try:
            header = [cell.strip() for cell in next(reader, [])]
            if not header or len(header) > MAX_COLUMNS or len(set(header)) != len(header):
                raise Problem(name + " has no usable header row")
            for row in reader:
                if not any(cell.strip() for cell in row):
                    continue
                if len(row) != len(header):
                    raise Problem(name + " has a row that does not fit its header")
                if len(rows) >= MAX_ROWS:
                    raise Problem(f"{name} has more than {MAX_ROWS} rows")
                rows.append([cell.strip() for cell in row])
        except (csv.Error, UnicodeDecodeError):
            raise Problem(name + " is not readable as a table") from None
    return header, rows


def column(header: list[str], name: str, where: str) -> int:
    if name not in header:
        raise Problem(f"{where} has no column {name}")
    return header.index(name)


def grouped(
    header: list[str], rows: list[list[str]], key: str, where: str
) -> dict[str, list[list[str]]]:
    """The rows of each unit, the units in the order they first appear."""
    index = column(header, key, where)
    units: dict[str, list[list[str]]] = {}
    for row in rows:
        if row[index]:
            units.setdefault(row[index], []).append(row)
    if len(units) > MAX_UNITS:
        raise Problem(f"more than {MAX_UNITS} values of {key}")
    return units


def episodes(samples: Samples, threshold: float) -> list[tuple[int, int, int, int]]:
    """The stretches where the signal is up, each with the sample before it and
    the sample after it. A stretch cut off by the start or the end of the unit
    is left out: its rise or its fall was not seen."""
    found: list[tuple[int, int, int, int]] = []
    start: int | None = None
    for index, (_, level) in enumerate(samples):
        up = level > threshold
        if up and start is None:
            start = index
        elif not up and start is not None:
            if start > 0 and index - start >= MIN_EPISODE:
                found.append((start - 1, start, index - 1, index))
            start = None
    return found


def shape(samples: Samples, threshold: float, measure: str) -> float | None:
    """One number for a unit's curve, or None when it shows no whole episode."""
    if measure == "peak":
        return max(level for _, level in samples)
    values = []
    for before, first, last, after in episodes(samples, threshold):
        levels = [level for _, level in samples[first : last + 1]]
        top = max(levels)
        first_top = first + levels.index(top)
        last_top = last - levels[::-1].index(top)
        if measure == "fall_time":
            values.append(samples[after][0] - samples[last_top][0])
        elif measure == "rise_time":
            values.append(samples[first_top][0] - samples[before][0])
        else:
            values.append(samples[after][0] - samples[before][0])
    return median(values) if values else None


def keeping(
    header: list[str], rows: list[list[str]], name: str, keeps: list[dict[str, Any]]
) -> list[list[str]]:
    """The rows of table ``name`` that every restriction on it keeps. A
    restricted comparison counts only rows that have an option and a number to
    judge by (``usable``, added by ``analyse``): its units and its population
    are then the same rows."""
    for step in keeps:
        if step["file"] != name:
            continue
        if step["op"] == "usable":
            option = column(header, step["option"], name)
            judged = column(header, step["outcome"], name)
            rows = [row for row in rows if row[option] and number(row[judged]) is not None]
            continue
        index = column(header, step["column"], name)
        if step["op"] == "within":
            low, high = step["low"], step["high"]
            for bound in (low, high):
                if isinstance(bound, bool) or not isinstance(bound, int | float):
                    raise Problem("a range is two numbers")
                if not math.isfinite(bound):
                    raise Problem("a range is two numbers")
            rows = [
                row for row in rows if (v := number(row[index])) is not None and low <= v <= high
            ]
        else:
            values = step["values"]
            if (
                not isinstance(values, list)
                or not 1 <= len(values) <= MAX_VALUES
                or not all(isinstance(value, str) and value for value in values)
            ):
                raise Problem("the values to keep are a short list of texts")
            allowed = set(values)
            rows = [row for row in rows if row[index] in allowed]
    return rows


def step_feature(
    folder: str, unit: str, step: dict[str, Any], keeps: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    header, rows = load(folder, step["file"])
    rows = keeping(header, rows, step["file"], keeps)
    along = column(header, step["along"], step["file"])
    signal = column(header, step["signal"], step["file"])
    if step["measure"] not in MEASURES:
        raise Problem("no such measure")
    levels = [v for row in rows if (v := number(row[signal])) is not None]
    if not levels:
        raise Problem(step["signal"] + " holds no numbers")
    low, high = min(levels), max(levels)
    threshold = low + UP * (high - low)
    values = {}
    spans: dict[str, tuple[float, float]] = {}
    for name, mine in grouped(header, rows, unit, step["file"]).items():
        samples = [
            (t, v)
            for row in mine
            if (t := number(row[along])) is not None and (v := number(row[signal])) is not None
        ]
        samples.sort(key=lambda sample: sample[0])
        if samples:
            spans[name] = (samples[0][0], samples[-1][0])
        if len(samples) < MIN_SAMPLES or high == low:
            continue
        value = shape(samples, threshold, step["measure"])
        if value is not None:
            values[name] = tidy(value)
    listed = list(grouped(header, rows, unit, step["file"]))
    # The order of recording is the signal's own clock when the units follow
    # one another on it; where each unit starts its clock again, it is the
    # order in which the units stand in this table.
    timed = sorted((name for name in listed if name in spans), key=lambda name: spans[name])
    one_clock = all(
        spans[later][0] >= spans[earlier][1]
        for earlier, later in zip(timed, timed[1:], strict=False)
    )
    if one_clock:
        listed = timed + [name for name in listed if name not in spans]
    return values, listed


def step_value(
    folder: str, unit: str, step: dict[str, Any], keeps: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    header, rows = load(folder, step["file"])
    rows = keeping(header, rows, step["file"], keeps)
    index = column(header, step["column"], step["file"])
    reduce = step.get("reduce", "median")
    if reduce not in REDUCES:
        raise Problem("no such way to reduce")
    values = {}
    units = grouped(header, rows, unit, step["file"])
    for name, mine in units.items():
        cells = [v for row in mine if (v := number(row[index])) is not None]
        if not cells:
            continue
        if reduce == "median":
            values[name] = median(cells)
        elif reduce == "mean":
            values[name] = sum(cells) / len(cells)
        elif reduce in ("min", "max"):
            values[name] = min(cells) if reduce == "min" else max(cells)
        else:
            values[name] = cells[0] if reduce == "first" else cells[-1]
        values[name] = tidy(values[name])
    return values, list(units)


def step_label(
    folder: str, unit: str, step: dict[str, Any], keeps: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    header, rows = load(folder, step["file"])
    rows = keeping(header, rows, step["file"], keeps)
    index = column(header, step["column"], step["file"])
    values = {}
    units = grouped(header, rows, unit, step["file"])
    for name, mine in units.items():
        cells = {row[index] for row in mine if row[index]}
        if len(cells) > 1:
            raise Problem(
                f"{step['column']} is not the same in every row of one {unit}: they cannot be "
                "compared as units"
            )
        if cells:
            values[name] = cells.pop()
    return values, list(units)


# ---- the two analyses, and their controls --------------------------------------------------


def ranks(values: list[float]) -> list[float]:
    """Ranks from 1, the same rank (their middle) for equal values."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start
        while end + 1 < len(order) and values[order[end + 1]] == values[order[start]]:
            end += 1
        for position in range(start, end + 1):
            out[order[position]] = (start + end) / 2 + 1
        start = end + 1
    return out


def correlation(a: list[float], b: list[float]) -> float | None:
    """How far two lists of ranks go together, from -1 to 1, or None when one never varies."""
    n = len(a)
    mean_a, mean_b = sum(a) / n, sum(b) / n
    var_a = sum((x - mean_a) ** 2 for x in a)
    var_b = sum((y - mean_b) ** 2 for y in b)
    if var_a == 0 or var_b == 0:
        return None
    both = sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b, strict=True))
    return both / math.sqrt(var_a * var_b)


class Shuffler:
    """The same shuffles for the same seed, on any machine (xorshift64*)."""

    def __init__(self, seed: int) -> None:
        self.state = (seed * 2685821657736338717 + 1442695040888963407) % 2**64 or 1

    def below(self, limit: int) -> int:
        x = self.state
        x ^= x >> 12
        x ^= (x << 25) % 2**64
        x ^= x >> 27
        self.state = x
        return ((x * 2685821657736338717) % 2**64 >> 11) % limit

    def shuffled(self, values: list[Any]) -> list[Any]:
        out = list(values)
        for index in range(len(out) - 1, 0, -1):
            other = self.below(index + 1)
            out[index], out[other] = out[other], out[index]
        return out


def chance(
    observed: float | None,
    again: Callable[[list[Any]], float | None],
    values: list[Any],
    shuffles: int,
    seed: int,
) -> float:
    """The share of shuffles of ``values`` that do at least as well as what was
    observed. One is added to both counts: what was seen is itself one ordering."""
    if observed is None:
        return 1.0
    shuffler = Shuffler(seed)
    as_good = 0
    for _ in range(shuffles):
        got = again(shuffler.shuffled(values))
        if got is not None and got >= observed - 1e-12:
            as_good += 1
    return (as_good + 1) / (shuffles + 1)


def relation(
    xs: list[float], ys: list[float], shuffles: int, seed: int
) -> tuple[float | None, float]:
    rx, ry = ranks(xs), ranks(ys)
    r = correlation(rx, ry)
    strength = None if r is None else abs(r)

    def again(shuffled: list[Any]) -> float | None:
        got = correlation(rx, shuffled)
        return None if got is None else abs(got)

    return r, chance(strength, again, ry, shuffles, seed)


def separation(labels: list[str], ys: list[float]) -> dict[str, Any] | None:
    """The option with the lowest middle value, and the smallest share of
    pairings with another option in which it is really the lower."""
    groups: dict[str, list[float]] = {}
    for label, y in zip(labels, ys, strict=True):
        groups.setdefault(label, []).append(y)
    if len(groups) < 2:
        return None
    names = sorted(groups, key=lambda name: (median(groups[name]), name))
    lowest = names[0]
    worst: tuple[float, int, int, str] | None = None
    for other in names[1:]:
        won = sum(1 for a in groups[lowest] for b in groups[other] if a < b)
        pairs = len(groups[lowest]) * len(groups[other])
        if worst is None or won / pairs < worst[0]:
            worst = (won / pairs, won, pairs, other)
    assert worst is not None
    return {
        "lowest": lowest,
        "share": worst[0],
        "won": worst[1],
        "pairs": worst[2],
        "groups": groups,
    }


def difference(
    labels: list[str], ys: list[float], shuffles: int, seed: int
) -> tuple[dict[str, Any] | None, float]:
    seen = separation(labels, ys)
    if seen is None:
        return None, 1.0

    def again(shuffled: list[Any]) -> float | None:
        got = separation(shuffled, ys)
        return None if got is None else got["share"]

    return seen, chance(seen["share"], again, labels, shuffles, seed)


def lopsided(labels: list[str], ranks_of: list[float]) -> float | None:
    """How far any one option stands apart from all the others in the order of
    recording: the share of pairings (one of its units, one of another's) in
    which it comes first, or last, whichever is larger. 0.5 is a mixed order
    and 1.0 an option recorded wholly before or wholly after the rest."""
    total = len(labels)
    sums: dict[str, float] = {}
    sizes: dict[str, int] = {}
    for label, rank in zip(labels, ranks_of, strict=True):
        sums[label] = sums.get(label, 0.0) + rank
        sizes[label] = sizes.get(label, 0) + 1
    worst = None
    for label, size in sizes.items():
        others = total - size
        if not others:
            continue
        # Pairings in which this option's unit has the lower rank (Mann-Whitney).
        first = size * others + size * (size + 1) / 2 - sums[label]
        share = first / (size * others)
        worst = max(worst or 0.0, share, 1 - share)
    return worst


def order_drift(
    labels: list[str], places: list[float], shuffles: int, seed: int
) -> tuple[float | None, float]:
    order = ranks(places)
    seen = lopsided(labels, order)
    return seen, chance(seen, lambda shuffled: lopsided(shuffled, order), labels, shuffles, seed)


def spread(values: list[float]) -> dict[str, float]:
    return {"low": min(values), "median": median(values), "high": max(values)}


def analyse(spec: dict[str, Any], folder: str) -> dict[str, Any]:
    unit = spec["unit"]
    steps = spec["steps"]
    if not isinstance(steps, list) or not steps:
        raise Problem(f"an experiment has two to {MAX_STEPS} steps")
    # Only the second language keeps rows. In the first there is no such step.
    keeps = [step for step in steps[:-1] if step["op"] in KEEPS]
    if keeps and (spec.get("language") != RESTRICTED or len(keeps) > MAX_KEEPS):
        raise Problem("no such step")
    if not 2 <= len(steps) - len(keeps) <= MAX_STEPS:
        raise Problem(f"an experiment has two to {MAX_STEPS} steps")
    if keeps:
        labels = [step for step in steps if step["op"] == "label"]
        judged = [step for step in steps if step["op"] == "value"]
        if len(labels) != 1 or len(judged) != 1 or labels[0]["file"] != judged[0]["file"]:
            raise Problem("rows are kept in the one table that is compared")
        usable = {
            "op": "usable",
            "file": labels[0]["file"],
            "option": labels[0]["column"],
            "outcome": judged[0]["column"],
        }
    if keeps and steps[-1]["op"] != "compare":
        raise Problem("rows are kept for a comparison of options, and for nothing else")
    kept = [usable, *keeps] if keeps else []
    shuffles = int(spec["decide"]["shuffles"])
    seed = int(spec["decide"]["seed"])
    if not 1 <= shuffles <= MAX_SHUFFLES:
        raise Problem("too many shuffles")
    held: dict[str, dict[str, Any]] = {}
    kinds: dict[str, str] = {}
    recorded: list[str] | None = None
    timed = False
    for step in steps[:-1]:
        if step["op"] in KEEPS:
            continue
        if step["op"] == "feature":
            values, order = step_feature(folder, unit, step, kept)
        elif step["op"] == "value":
            values, order = step_value(folder, unit, step, kept)
        elif step["op"] == "label":
            values, order = step_label(folder, unit, step, kept)
        else:
            raise Problem("no such step")
        held[step["as"]] = values
        kinds[step["as"]] = "label" if step["op"] == "label" else "number"
        # The order of recording: a signal's clock where there is one, and
        # otherwise the table the units are first listed in. Never a table
        # that is only looked up, whose rows may stand in any order.
        if step["op"] == "feature" and not timed:
            recorded, timed = order, True
        elif recorded is None:
            recorded = order
    last = steps[-1]
    if last["op"] == "relate":
        first, second = last["x"], last["y"]
    elif last["op"] == "compare":
        first, second = last["by"], last["y"]
    else:
        raise Problem("the last step relates or compares")
    wanted = ("label" if last["op"] == "compare" else "number", "number")
    if (kinds.get(first), kinds.get(second)) != wanted or first == second:
        raise Problem("the last step does not fit the steps before it")
    seen = recorded or []
    units = [name for name in seen if name in held[first] and name in held[second]]
    xs: list[Any] = [held[first][name] for name in units]
    ys: list[float] = [held[second][name] for name in units]
    places = [float(index) for index, name in enumerate(seen) if name in units]
    measure: dict[str, Any] = {
        "kind": "trial",
        "op": last["op"],
        "unit": unit,
        "units": len(units),
        "seen": len(seen),
        "dropped": len(seen) - len(units),
        "shuffles": shuffles,
        "seed": seed,
        "effect": None,
        "direction": "",
        "chance": 1.0,
        "groups": [],
        "pairs": 0,
        "pairs_lower": 0,
        "x": spread(xs) if xs and last["op"] == "relate" else None,
        "y": spread(ys) if ys else None,
        "controls": {
            "planted": {"effect": None, "chance": 1.0},
            "order": {"effect": None, "chance": 1.0},
        },
    }
    if keeps:
        measure["population"] = population(folder, steps, keeps, str(spec["unit"]))
    if len(units) < 3:
        return measure
    controls = measure["controls"]
    if last["op"] == "relate":
        r, p = relation(xs, ys, shuffles, seed)
        measure["effect"], measure["chance"] = r, p
        measure["direction"] = "" if r is None else "positive" if r > 0 else "negative"
        # Planted: the outcome made to follow the factor exactly.
        planted, p_planted = relation(xs, list(xs), shuffles, seed + 1)
        controls["planted"] = {"effect": planted, "chance": p_planted}
        drift, p_drift = relation(places, xs, shuffles, seed + 2)
        controls["order"] = {"effect": drift, "chance": p_drift}
        return measure
    if len(set(xs)) > MAX_OPTIONS:
        raise Problem(f"more than {MAX_OPTIONS} options")
    seen_apart, p = difference(xs, ys, shuffles, seed)
    if seen_apart is None:
        return measure
    measure["effect"], measure["chance"] = seen_apart["share"], p
    measure["direction"] = seen_apart["lowest"]
    measure["pairs"], measure["pairs_lower"] = seen_apart["pairs"], seen_apart["won"]
    measure["groups"] = [
        {"name": name[:80], "units": len(values), "median": median(values)}
        for name, values in sorted(seen_apart["groups"].items())
    ]
    # Planted: every unit of one option given a lower number than every other.
    names = sorted(seen_apart["groups"])
    put, p_put = difference(xs, [float(names.index(label)) for label in xs], shuffles, seed + 1)
    controls["planted"] = {"effect": put["share"] if put else None, "chance": p_put}
    # Any option, not only the winner: one recorded wholly last is as confounded.
    early, p_early = order_drift(xs, places, shuffles, seed + 2)
    controls["order"] = {"effect": early, "chance": p_early}
    return measure


def population(
    folder: str, steps: list[dict[str, Any]], keeps: list[dict[str, Any]], unit: str
) -> dict[str, Any]:
    """Which rows were compared: of the rows that have an option and a number
    to judge by, how many the restrictions kept and a unit counted (a row that
    names no unit is in none), and what the restrictions were."""
    label = next(step for step in steps if step["op"] == "label")
    value = next(step for step in steps if step["op"] == "value")
    name = label["file"]
    if value["file"] != name or any(step["file"] != name for step in keeps):
        raise Problem("rows are kept in the one table that is compared")
    header, rows = load(folder, name)
    option = column(header, label["column"], name)
    judged = column(header, value["column"], name)
    usable = [row for row in rows if row[option] and number(row[judged]) is not None]
    where: list[dict[str, Any]] = []
    for step in keeps:
        if step["op"] == "within":
            where.append({"column": step["column"], "low": step["low"], "high": step["high"]})
        else:
            where.append({"column": step["column"], "values": list(step["values"])})
    counted = keeping(header, usable, name, keeps)
    if unit in header:
        counted = [row for row in counted if row[header.index(unit)]]
    return {
        "file": name,
        "rows": len(usable),
        "kept": len(counted),
        "where": where,
    }


def main(argv: list[str]) -> int:
    try:
        spec = json.loads(sys.stdin.read())
        if not isinstance(spec, dict) or spec.get("language") not in LANGUAGES:
            raise Problem("not an experiment in " + " or ".join(LANGUAGES))
        result: dict[str, Any] = {"measure": analyse(spec, argv[1])}
    except Problem as exc:
        result = {"problem": str(exc)[:300]}
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        result = {"problem": "the experiment is not in the form the interpreter reads"}
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
