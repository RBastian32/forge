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

This module reads text and returns text. It runs nothing.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from typing import Any

from forge.discovery.words import terms

LANGUAGE = "forge-experiment/1"
TOP = ("language", "id", "ask", "question", "unit", "steps", "prediction", "decide", "controls")
STEPS: dict[str, tuple[str, ...]] = {
    "feature": ("op", "as", "file", "signal", "along", "measure"),
    "value": ("op", "as", "file", "column", "reduce"),
    "label": ("op", "as", "file", "column"),
    "relate": ("op", "x", "y"),
    "compare": ("op", "by", "y"),
}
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
    if spec["language"] != LANGUAGE:
        wrong.append(f"language: only {LANGUAGE} is read")
    if not isinstance(spec["id"], str) or not _ID.fullmatch(spec["id"]):
        wrong.append("id: lower-case letters, digits and hyphens")
    for key in ("ask", "question", "unit"):
        if not _text(spec[key]):
            wrong.append(f"{key}: a line of text, not too long (at most {MAX_TEXT} characters)")
    if spec["ask"] not in asks:
        wrong.append("ask: the experiment must name a sentence of the request, word for word")

    # ---- the steps ---------------------------------------------------------------------
    steps = spec["steps"]
    if not isinstance(steps, list) or not 2 <= len(steps) <= MAX_STEPS:
        return [*wrong, f"steps: a list of two to {MAX_STEPS} steps"]
    tables: dict[str, tuple[list[str], list[list[str]]]] = {}
    made: dict[str, str] = {}
    used: list[tuple[str, str]] = []  # (file, column) that the experiment measures
    last_op = ""
    source: dict[str, tuple[str, str]] = {}
    for number, step in enumerate(steps, 1):
        where = f"step {number}"
        if not isinstance(step, dict) or step.get("op") not in STEPS:
            wrong.append(f"{where}: op must be one of {', '.join(STEPS)}")
            continue
        op = step["op"]
        if set(step) != set(STEPS[op]):
            wrong.append(f"{where}: a {op} step has exactly {', '.join(STEPS[op])}")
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

    # ---- are the units repeated samples of something larger? ----------------------------
    if last_op == "compare" and not wrong:
        label = next(step for step in steps if step["op"] == "label")
        header, rows = tables[label["file"]]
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
