"""Iterative discovery: after the first pass, decide from what was seen what to check next.

One pass asks its questions once. Where the full data turn out to be
confounded (another recorded column differs between the options), the only
experiment it can draft still counts every row, and the decision stays open.
This module is the loop that comes after, when it is asked for:

1. *Read the evidence again.* For every comparison of options the first pass
   made: what the rows showed, which recorded conditions differ between the
   options, where the options overlap in them, and what the experiments so
   far concluded.
2. *Design at most one follow-up check* for a comparison that is still open:
   the same comparison, counted once per unit, on only the rows where every
   differing condition lies where all options have rows. The restriction is
   worked out from the conditions and never from the outcome, the prediction
   and the rule are fixed before it runs, and the alternatives that were not
   taken are written down with the reason.
3. *Validate, confine, run, judge*, exactly as a first-pass experiment
   (``lab.attempt``): the validator recomputes the restriction itself.
4. *Record what changed* and go round again, until the evidence is sufficient,
   data are missing, no new experiment would mean anything, a safety check
   failed, or the budget ran out.

A check is never run twice. A proposal that would compare the same rows by the
same units as something already done is suppressed, and a check that cannot
reach the rule's minimum number of units is not run at all: the report says
what a person has to record instead.

Nothing here knows a subject, sends anything, or runs anything outside the
cell. What it adds to the analysis is worked out again from the saved record
(``apply``), so a report can be replayed from its ``report.json``.
"""

from __future__ import annotations

import bisect
import time
from collections.abc import Callable
from typing import Any

from forge.discovery import lab, recipe, tables
from forge.discovery.compare import code, names, safe

Row = dict[str, Any]
ROUNDS = 3
MOST_ROUNDS = 6
SECONDS = 60.0
MOST_SECONDS = 300.0
STOPS = {
    "sufficient": "sufficient evidence",
    "missing_data": "missing data",
    "no_new_experiment": "no meaningful new experiment",
    "safety": "a safety check failed",
    "budget": "the budget ran out",
}
# Which reason is reported when several comparisons stopped for different ones.
_ORDER = ("safety", "budget", "missing_data", "no_new_experiment", "sufficient")
# What a step that keeps rows by value may list, as the validator and the
# interpreter have it, and the characters no value in an experiment may carry.
MOST_VALUES = 40
# What one experiment may carry and count: the validator's and the interpreter's
# limits, which a design has to stay inside.
MOST_KEEPS = 3
MOST_UNITS = 500
_MARKUP = set("`[]<>|*!\\\n\r")
EVEN = (0.3, 0.7)
_DECISIVE = ("supported", "contradicted")


def limits_problem(rounds: int, seconds: float) -> str:
    """Why these limits cannot be used, or "". Asked before anything is spent."""
    if 1 <= rounds <= MOST_ROUNDS and 0 < seconds <= MOST_SECONDS:
        return ""
    return (
        f"Iteration stays small: at most {MOST_ROUNDS} rounds (--max-rounds) and "
        f"{MOST_SECONDS:g} s for all of them together (--iterate-seconds)."
    )


# ---- what a comparison's table looks like -----------------------------------------------------


def _groups(rows: list[list[str]], option: int, index: int) -> bool:
    """Whether a column groups the rows into units: each value goes with one
    option, and some value has more than one row."""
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


def _grouped(header: list[str], rows: list[list[str]], option: int, skip: set[int]) -> list[str]:
    """The columns that group these rows into units, the coarsest first."""
    found = []
    for index, name in enumerate(header):
        if index not in skip and _groups(rows, option, index):
            found.append((len({row[index] for row in rows if row[index]}), index, name))
    return [name for _, _, name in sorted(found)]


def _ordinal(rows: list[list[str]], index: int) -> bool:
    """Whether a column only restates the order of recording: a number in every
    row, strictly rising or strictly falling down the file (a counter, a
    timestamp). Whether an option moved with that order is what an
    experiment's order control tests, so it is not matched on as well."""
    values = [tables.number(row[index]) for row in rows]
    if len(values) < 3 or any(value is None for value in values):
        return False
    steps = [b - a for a, b in zip(values, values[1:], strict=False)]  # type: ignore[operator]
    return all(step > 0 for step in steps) or all(step < 0 for step in steps)


def _apart(rows: list[list[str]], option: int, index: int) -> bool:
    """Whether the options lie apart in a column of numbers: for two of them,
    one is the higher in most pairings of their rows. For a column that follows
    the order of recording, that is one option recorded later than another."""
    values: dict[str, list[float]] = {}
    for row in rows:
        value = tables.number(row[index])
        if value is None:
            return False
        values.setdefault(row[option], []).append(value)
    found = sorted(values)
    for place, one in enumerate(found):
        for two in found[place + 1 :]:
            ranked = sorted(values[two])
            above = sum(bisect.bisect_left(ranked, value) for value in values[one])
            level = sum(bisect.bisect_right(ranked, value) for value in values[one]) - above
            share = (above + level / 2) / (len(values[one]) * len(ranked))
            if not EVEN[0] <= share <= EVEN[1]:
                return True
    return False


def _listable(value: str) -> bool:
    """Whether a cell's value may be written into an experiment."""
    return 0 < len(value) <= 200 and value.isprintable() and not set(value) & _MARKUP


def _span(cells: list[str]) -> str:
    """Where an option was recorded in a column, in a few words."""
    filled = [cell for cell in cells if cell]
    numbers = [tables.number(cell) for cell in filled]
    if filled and all(value is not None for value in numbers):
        values = [value for value in numbers if value is not None]
        low, high = min(values), max(values)
        return f"{low:g}" if low == high else f"{low:g} to {high:g}"
    distinct = sorted(set(filled))
    return names(distinct, 4) if distinct else "nothing"


def structure(found: dict[str, recipe.Table], file: str, by: str, outcome: str) -> Row | None:
    """What the loop needs to know about one comparison's table: which recorded
    conditions differ between the options, where the options overlap in them,
    which rows that leaves, whether those rows are alike, and what the units
    are. Worked out from the conditions alone: the outcome is used only to tell
    which rows can be compared at all.

    Nothing the table check would call a difference is dropped here. A column
    that differs is a condition to match on, unless it cannot be matched on at
    all: one that only follows the order of recording (``order``), or one whose
    every value has a single option (``unit``). Those leave no rows to compare.
    """
    table = found.get(file)
    if table is None or by not in table[0] or outcome not in table[0] or by == outcome:
        return None
    header, every = table
    option, judged = header.index(by), header.index(outcome)
    usable = [row for row in every if row[option] and tables.number(row[judged]) is not None]
    unreadable = sum(1 for row in every if row[judged] and tables.number(row[judged]) is None)
    groups: dict[str, list[int]] = {}
    for index, row in enumerate(usable):
        groups.setdefault(row[option], []).append(index)
    groups = dict(sorted(groups.items()))
    if not 2 <= len(groups) <= tables.MAX_OPTIONS:
        return None
    fixed = {option, judged}
    ordinal = {i for i in range(len(header)) if i not in fixed and _ordinal(usable, i)}
    grouping = _grouped(header, usable, option, fixed)
    differing = [c for c in tables._conditions(header, usable, groups, fixed) if c["differs"]]
    flagged = {c["column"] for c in differing}
    # A column that groups the rows is a unit to count. A column of numbers is
    # not, when the options lie apart in it the way they would in a condition:
    # it is then a level, or an order of recording, that no two options share.
    # Names have no order to go by, so a column of names is always a unit, and
    # a preference then has to be earned by counting its values.
    countable = [
        name
        for name in grouping
        if name not in flagged
        or not any(tables.number(row[header.index(name)]) is not None for row in usable)
    ]
    differing = [c for c in differing if c["column"] not in countable]
    conditions: list[Row] = []
    where: list[Row] = []
    kept = list(range(len(usable)))
    overlap = True
    for entry in differing:
        index = header.index(entry["column"])
        kind = (
            "order" if index in ordinal else "unit" if entry["column"] in grouping else "condition"
        )
        spans = {name: _span([usable[i][index] for i in mine]) for name, mine in groups.items()}
        conditions.append(
            {"column": entry["column"], "how": entry["how"], "spans": spans, "kind": kind}
        )
        if kind != "condition":
            overlap = False  # nothing to match on: no rows are alike in it
        elif entry.get("low") is not None:
            low, high = float(entry["low"]), float(entry["high"])
            if low > high:
                overlap = False
                continue
            where.append({"column": entry["column"], "low": low, "high": high})
            kept = [
                i
                for i in kept
                if (value := tables.number(usable[i][index])) is not None and low <= value <= high
            ]
        else:
            shared = list(entry.get("common") or [])
            if not shared:
                overlap = False
                continue
            where.append({"column": entry["column"], "values": shared})
            kept = [i for i in kept if usable[i][index] in shared]
    rows = [usable[i] for i in kept] if overlap else []
    left: dict[str, list[int]] = {name: [] for name in groups}
    for index, row in enumerate(rows):
        left[row[option]].append(index)
    overlap = overlap and all(left.values())
    still: list[Row] = []
    units = countable
    if overlap and conditions:
        # Units are the columns that group all the rows. A column that only
        # separates the options among the rows kept is a difference, not a unit.
        units = [name for name in countable if _groups(rows, option, header.index(name))]
        skip = fixed | ordinal | {header.index(name) for name in countable}
        still = [
            {"column": c["column"], "how": c["how"], "kind": "condition"}
            for c in tables._conditions(header, rows, left, skip)
            if c["differs"]
        ]
        # The order of recording is not matched on, and the unit is counted. But
        # where the options lie apart in either, they were recorded at different
        # times, and whatever changed meanwhile goes with the option.
        timed = sorted(ordinal | ({header.index(units[0])} if units else set()))
        still += [
            {
                "column": header[index],
                "how": "one option was recorded later than another in most pairings of rows",
                "kind": "order",
            }
            for index in timed
            if _apart(rows, option, index)
        ]
        # A column whose every value has one option among the rows kept, and
        # holds more than one unit: the units within it are repeated samples.
        counted_by = header.index(units[0]) if units else None
        named = {c["column"] for c in still}
        for index, name in enumerate(header):
            if index in fixed or index == counted_by or name in named:
                continue
            held: dict[str, set[str]] = {}
            size: dict[str, int] = {}
            inside: dict[str, set[Any]] = {}
            for place, row in enumerate(rows):
                if row[index]:
                    held.setdefault(row[index], set()).add(row[option])
                    size[row[index]] = size.get(row[index], 0) + 1
                    inside.setdefault(row[index], set()).add(
                        place if counted_by is None else row[counted_by]
                    )
            if (
                len(held) >= len(groups)
                and all(len(mine) == 1 for mine in held.values())
                and any(count > 1 for count in size.values())
                and any(len(mine) > 1 for mine in inside.values())
            ):
                still.append(
                    {
                        "column": name,
                        "how": "each of its values has one option, so what is counted within "
                        "one is repeated samples of it",
                        "kind": "group",
                    }
                )
    # Whole units, or none of one: rows kept out of the middle of a unit are a
    # part of it, and what changes in the course of a unit goes with the option.
    split = {"cut": 0, "of": 0}
    if overlap and conditions and units:
        index = header.index(units[0])
        taken = set(kept)
        within = {row[index] for row in rows if row[index]}
        cut = {
            row[index]
            for place, row in enumerate(usable)
            if place not in taken and row[index] in within
        }
        split = {"cut": len(cut), "of": len(within)}
    population = rows if overlap and conditions else usable
    unit: Row = {"column": "", "rows": False, "per_option": {}}
    if units:
        index = header.index(units[0])
        unit = {
            "column": units[0],
            "rows": False,
            "per_option": {
                name: len({row[index] for row in population if row[option] == name and row[index]})
                for name in groups
            },
        }
    elif overlap or not conditions:
        taken = fixed | {header.index(c["column"]) for c in conditions}
        for index, name in enumerate(header):
            cells = [row[index] for row in population]
            if index not in taken and cells and all(cells) and len(set(cells)) == len(cells):
                per_option = {
                    name_: sum(1 for row in population if row[option] == name_) for name_ in groups
                }
                unit = {"column": name, "rows": True, "per_option": per_option}
                break
    # The rows a follow-up would count: a row that names no unit is in none.
    counted = len(rows) if conditions else len(usable)
    if conditions and unit["column"] and not unit["rows"]:
        index = header.index(unit["column"])
        counted = sum(1 for row in rows if row[index])
    return {
        "file": file,
        "by": by,
        "outcome": outcome,
        "rows": len(usable),
        "sizes": {name: len(mine) for name, mine in groups.items()},
        "unreadable": unreadable,
        "options": list(groups),
        "grouping": countable,
        "conditions": conditions,
        "where": where,
        "overlap": overlap,
        "kept": counted,
        "still": still,
        "split": split,
        "unit": unit,
    }


# ---- reading the evidence ---------------------------------------------------------------------


def _key(row: Row) -> tuple[str, str, str]:
    return str(row["file"]), str(row["by"]), str(row["outcome"])


def compared(spec: Row) -> str:
    """The column whose options a comparison experiment compares, or ""."""
    steps = spec.get("steps") or []
    last = steps[-1] if steps else {}
    for step in steps:
        if step.get("op") == "label" and step.get("as") == last.get("by"):
            return str(step.get("column", ""))
    return ""


def _restricted(trial: Row) -> bool:
    return any(step.get("op") in ("within", "among") for step in trial["spec"]["steps"])


def _said(trial: Row) -> Row:
    """The verdict, worked out again from the experiment, its rule and its
    numbers: what a record says the verdict was is not what anything rests on."""
    return lab.verdict(trial["spec"], trial["status"], trial["measure"], trial["detail"])


said = _said


def _made(trial: Row) -> tuple[str, str, str] | None:
    """The comparison an experiment made, read from its steps."""
    try:
        return lab._comparison(trial)
    except (StopIteration, KeyError, IndexError, TypeError):
        return None


def _counted(step: Row) -> Row:
    """The rows a round compared: the restrictions from the experiment's own
    steps, and how many rows it counted from what it reported. What the record
    says a verdict was about is not what anything rests on."""
    trial, stated = step["trial"], step["binding"]["population"]
    where = [
        {"column": s["column"], "values": list(s["values"])}
        if s["op"] == "among"
        else {"column": s["column"], "low": s["low"], "high": s["high"]}
        for s in trial["spec"]["steps"]
        if s.get("op") in ("within", "among")
    ]
    told = (trial.get("measure") or {}).get("population") or {}
    return {
        "file": str(told.get("file", stated["file"])),
        "rows": told.get("rows", stated["rows"]),
        "kept": told.get("kept", stated["kept"]),
        "where": where,
    }


def _evidence(
    checks: list[Row], rows: list[Row], trials: list[Row], rounds: list[Row], facts: list[Row]
) -> list[Row]:
    """Everything known about each comparison of options, in the plan's order."""
    by_check = {row["check"]: row for row in rows}
    found: dict[tuple[str, str, str], Row] = {}
    for check in checks:
        args = check.get("args") or {}
        if check.get("probe") != "table.compare" or not all(
            isinstance(args.get(k), str) for k in ("file", "by", "outcome")
        ):
            continue
        key = _key(args)
        ev = found.setdefault(
            key,
            {
                "file": key[0],
                "by": key[1],
                "outcome": key[2],
                "recorded": None,
                "recorded_check": "",
                "recorded_state": "absent",
                "recorded_detail": "",
                "matched": None,
                "matched_check": "",
                "matched_detail": "",
                "ways": [],
                "first": [],
                "follow": [],
                "facts": None,
            },
        )
        row = by_check.get(check["id"])
        measure = row.get("measure") if row and row["status"] == "observed" else None
        side = "matched" if args.get("matched") else "recorded"
        if not ev[f"{side}_check"]:
            ev[f"{side}_check"] = check["id"]
            ev[side] = measure if measure and measure.get("kind") == "compare" else None
            if side == "matched" and row is not None and ev[side] is None:
                ev["matched_detail"] = str(row.get("detail") or row["status"])
            if side == "recorded":
                # Left out by the limit on checks, or run without a comparison to show.
                skipped = row is not None and row["status"] == "not_run" and not row.get("ran")
                ev["recorded_state"] = (
                    "observed" if ev[side] is not None else "left_out" if skipped else "failed"
                )
                ev["recorded_detail"] = str((row or {}).get("detail") or "")
        if side == "matched" and check.get("via") and check["via"] not in ev["ways"]:
            ev["ways"].append(check["via"])
    for trial in trials:
        compared = lab._comparison(trial)
        if compared in found and not _restricted(trial):
            found[compared]["first"].append(trial)
    for step in rounds:
        # By what its experiment compared, not by where the record files it.
        made = _made(step["trial"])
        if made in found:
            found[made]["follow"].append(step)
    for entry in facts:
        if _key(entry) in found:
            found[_key(entry)]["facts"] = entry
    return list(found.values())


def _conditions(ev: Row) -> list[str]:
    """The recorded conditions that differ between the options on all rows."""
    if ev["facts"] is not None:
        return [c["column"] for c in ev["facts"]["conditions"]]
    return list((ev["recorded"] or {}).get("differing") or [])


def _where(where: list[Row]) -> str:
    """Which rows a restriction keeps, in words."""
    parts = []
    for entry in where:
        if "values" in entry:
            values = entry["values"]
            said = code(values[0]) if len(values) == 1 else "one of " + names(values, 4)
            parts.append(f"{code(entry['column'])} is {said}")
        else:
            parts.append(
                f"{code(entry['column'])} is between {entry['low']:g} and {entry['high']:g}"
            )
    return " and ".join(parts)


def _same_rows(ev: Row) -> bool:
    """Whether the table check on matched rows compared exactly the rows a
    follow-up would keep."""
    measure, facts = ev["matched"], ev["facts"]
    return bool(
        measure
        and facts
        and measure.get("matched_on") == [w["column"] for w in facts["where"]]
        and measure.get("kept") == facts["kept"]
        and measure.get("enough")
        and not measure.get("differing")
        and not facts["still"]
    )


def _clear(measure: Row | None) -> str:
    """The option a row-by-row comparison clearly had lower, or ""."""
    if measure and measure.get("enough") and measure.get("apart") and not measure.get("level"):
        return str(measure["lowest"])
    return ""


def _repeated(ev: Row) -> bool:
    """Whether the rows are repeated samples of units: a column groups them,
    each of its values with one option."""
    facts = ev["facts"]
    return bool(facts and facts["unit"]["column"] and not facts["unit"]["rows"])


def _enough(ev: Row) -> bool:
    """Whether every option has the rows a comparison needs."""
    if ev["recorded"] is not None:
        return bool(ev["recorded"].get("enough"))
    return bool(min(ev["facts"]["sizes"].values()) >= tables.MIN_ROWS)


def decision(ev: Row) -> Row:
    """Where one comparison stands: the option to prefer or none, what that
    rests on, and the rows it holds for. From the measures and the verdicts
    alone."""
    by, outcome = code(ev["by"]), code(ev["outcome"])
    out: Row = {
        "file": ev["file"],
        "by": ev["by"],
        "outcome": ev["outcome"],
        "question": f"Which option of {by} has the lower {outcome}?",
        "prefer": None,
        "state": "open",
        "scope": "",
        "why": "",
        "rests_on": [],
    }
    recorded, known = ev["recorded"], ev["facts"]
    if recorded is None and known is None:
        out["why"] = "The rows could not be compared."
        return out
    if recorded is None and ev["recorded_state"] != "absent":
        out["why"] = "The table check on all rows did not compare them."
        return out
    if not _enough(ev):
        out["why"] = "Too few rows for an option to say anything."
        return out
    total = recorded["rows"] if recorded is not None else known["rows"]
    conditions = _conditions(ev)
    place = code(ev["file"])
    if not conditions and recorded is None and not ev["first"]:
        out["why"] = "No check compared all the rows, and no column groups them into units."
        return out
    if not conditions and not ev["first"] and _repeated(ev):
        unit = known["unit"]
        had = " and ".join(f"{code(name)} {size}" for name, size in unit["per_option"].items())
        out["why"] = (
            f"Every row of one {code(unit['column'])} has the same option, so the rows are "
            f"repeated samples, and there are too few values of {code(unit['column'])} to "
            f"count ({had})."
        )
        return out
    if not conditions:
        if ev["first"]:
            trial = ev["first"][0]
            said = _said(trial)
            out["rests_on"] = [trial["id"]]
            if said["state"] == "supported":
                unit = code(trial["spec"]["unit"])
                out.update(
                    prefer=str(trial["measure"]["direction"]),
                    state="supported",
                    scope=f"all {total} rows of {place}, counting each {unit} once",
                )
            else:
                out["why"] = said["text"]
            return out
        out["rests_on"] = [ev["recorded_check"]]
        out.update(
            prefer=_clear(recorded) or None,
            state="rows_only",
            scope=f"all {total} rows of {place}, row by row",
        )
        if not out["prefer"]:
            out["why"] = "Row by row the options could not be told apart."
        return out
    differing = names(conditions)
    if ev["follow"]:
        step = ev["follow"][-1]
        trial = step["trial"]
        said = _said(trial)
        out["rests_on"] = [trial["id"]]
        if said["state"] == "supported":
            population = _counted(step)
            unit = code(trial["spec"]["unit"])
            out.update(
                prefer=str(trial["measure"]["direction"]),
                state="supported",
                scope=f"the {population['kept']} of {population['rows']} rows of {place} where "
                f"{_where(population['where'])}, counting each {unit} once",
            )
        else:
            out["why"] = said["text"]
        return out
    facts = ev["facts"]
    if facts and facts["unit"]["rows"] and _same_rows(ev):
        measure = ev["matched"]
        out["rests_on"] = [ev["matched_check"]]
        out.update(
            prefer=_clear(measure) or None,
            state="rows_only",
            scope=f"the {measure['kept']} of {measure['rows']} rows of {place} where "
            f"{_where(facts['where'])}, row by row",
        )
        if not out["prefer"]:
            out["why"] = "Row by row the matched rows could not tell the options apart."
        return out
    verb = "differs" if len(conditions) == 1 else "differ"
    out["why"] = (
        f"{differing} {verb} between the options on all rows, and no check has compared "
        "them where that is alike, counting each unit once."
    )
    return out


def _decided(found: Row) -> str:
    """A decision in a few words."""
    if found["prefer"]:
        how = "by a controlled comparison" if found["state"] == "supported" else "row by row only"
        return f"prefer {code(found['prefer'])} ({how}; {found['scope']})"
    return "no option preferred"


# ---- designing the next check -----------------------------------------------------------------


def _signature(ev: Row, unit: str, where: list[Row]) -> tuple[Any, ...]:
    kept = tuple(
        (w["column"], tuple(w["values"])) if "values" in w else (w["column"], w["low"], w["high"])
        for w in where
    )
    return (ev["file"], ev["by"], ev["outcome"], unit, kept)


def _tried(evs: list[Row]) -> dict[tuple[Any, ...], str]:
    """Every comparison already made, by what it compared: the same rows, by
    the same units, would be the same check again."""
    done: dict[tuple[Any, ...], str] = {}
    for ev in evs:
        if ev["recorded"] is not None:
            done[_signature(ev, "", [])] = f"the table check {code(ev['recorded_check'])}"
        if _same_rows(ev):
            done[_signature(ev, "", ev["facts"]["where"])] = (
                f"the table check {code(ev['matched_check'])}"
            )
        for trial in ev["first"]:
            done[_signature(ev, trial["spec"]["unit"], [])] = f"the experiment {code(trial['id'])}"
        for step in ev["follow"]:
            population = _counted(step)
            unit = "" if step["binding"]["units"].get("rows") else step["trial"]["spec"]["unit"]
            done[_signature(ev, unit, population["where"])] = f"round {step['round']}"
    return done


def _more(facts: Row, need: int) -> str:
    """How many more units each option needs, in words."""
    short = {
        name: need - count for name, count in facts["unit"]["per_option"].items() if count < need
    }
    return " and ".join(f"{count} more for {code(name)}" for name, count in short.items())


def _units(facts: Row) -> str:
    column = facts["unit"]["column"]
    return f"values of {code(column)}" if column else "rows"


def _stop(
    reason: str, text: str, needs: list[str] | None = None, then: str = "", **more: Any
) -> Row:
    """Why a comparison has no further check: the reason, what a person has to
    supply for it to go on, and otherwise the next step."""
    return {
        "kind": "stop",
        "reason": reason,
        "text": text,
        "needs": needs or [],
        "then": then,
        **more,
    }


def _ends(out: Row) -> bool:
    """Whether what one comparison came to ends the rounds for every other."""
    return bool(
        out["kind"] == "stop" and out["reason"] in ("safety", "budget") and not out.get("own")
    )


def _settled(ev: Row, said: Row, trial: Row, where: str = "") -> Row:
    """What an experiment's verdict leaves to do for its comparison. ``where``
    names the rows of a follow-up; a first-pass experiment used all of them,
    and the first pass has already said what comes next."""
    state = said["state"]
    name = code(trial["id"])
    by = code(ev["by"])
    unit = code(trial["spec"]["unit"])
    scope = f"where {where}" if where else "on all rows"
    more = (
        [
            f"Record more values of {unit} for each option of {by} where {where}, in a mixed "
            f"order, or run a trial: every option of {by} under the same conditions."
        ]
        if where
        else [said["next"]]
    )
    if state == "supported":
        return _stop(
            "sufficient",
            f"{name} supports one option of {by} {scope}, by the rule fixed beforehand, and its "
            "controls passed. Nothing in this sample could add to that.",
            then=said["next"] if where else "",
        )
    if state == "contradicted":
        return _stop(
            "sufficient",
            f"{name} found the opposite of what the rows had shown {scope}: that is enough to "
            f"withdraw the preference, and no option of {by} is preferred.",
            then=said["next"] if where else "",
        )
    if state == "not_run" and trial["status"] == "timeout":
        return _stop(
            "budget",
            f"{name} was not finished: {safe(trial['detail'])}. Nothing is concluded from it. "
            "Run again with a higher --iterate-seconds.",
            ["Run again with a higher --iterate-seconds."],
        )
    if state == "not_run":
        safety = trial["status"] in ("invalid", "blocked")
        # The validator refusing the first pass's experiment for one comparison
        # says nothing about another's. A refused round, or a cell that could
        # not be shown closed, ends the rounds for all.
        own: dict[str, Any] = {"own": True} if trial["status"] == "invalid" and not where else {}
        return _stop(
            "safety" if safety else "no_new_experiment",
            f"{name} was not run: {said['text']}",
            [said["next"]],
            **own,
        )
    if state == "not_shown":
        return _stop(
            "no_new_experiment",
            f"{name} could have shown a difference {scope} and did not. Counting the same rows "
            "again another way would be trying until something shows.",
            more,
        )
    return _stop("missing_data", f"{name} could not settle it {scope}: {said['text']}", more)


def _propose(
    ev: Row, tried: dict[tuple[Any, ...], str], number: int, asks: list[str] | None = None
) -> Row:
    """What to do next for one comparison: a check to run, or why there is none.
    Without ``asks`` the check is named and not drafted."""
    by, outcome, place = code(ev["by"]), code(ev["outcome"]), code(ev["file"])
    recorded, facts = ev["recorded"], ev["facts"]
    least = tables.MIN_ROWS
    if facts is None:
        return _stop(
            "missing_data",
            f"The rows of {place} could not be compared by {by}.",
            [
                f"Bring rows of {place} with at least two options of {by} and a number for "
                f"{outcome}."
            ],
        )
    if recorded is None and ev["recorded_state"] == "left_out":
        return _stop(
            "budget",
            f"The table check {code(ev['recorded_check'])} was left out "
            f"({safe(ev['recorded_detail'])}), so the rounds had nothing to start from. Run "
            "again with a higher --max-checks.",
            ["Run again with a higher --max-checks."],
        )
    if recorded is None and ev["recorded_state"] == "failed":
        detail = safe(ev["recorded_detail"]) or "no comparison came back"
        return _stop(
            "missing_data",
            f"The table check {code(ev['recorded_check'])} did not compare the rows of {place} "
            f"({detail}).",
            [f"See why {code(ev['recorded_check'])} could not compare the rows: {detail}."],
        )
    if not _enough(ev):
        had = ", ".join(f"{code(name)} {size}" for name, size in facts["sizes"].items())
        return _stop(
            "missing_data",
            f"Too few rows for an option of {by} ({had}; at least {least} each are needed).",
            [f"Record at least {least} rows for each option of {by} in {place} (now: {had})."],
        )
    conditions = _conditions(ev)
    if not conditions and not ev["first"] and _repeated(ev):
        need = int(recipe.COMPARE["min_units"])
        unit = facts["unit"]
        had = " and ".join(f"{code(name)} {size}" for name, size in unit["per_option"].items())
        return _stop(
            "missing_data",
            f"Every row of one {code(unit['column'])} has the same option of {by}, so the rows "
            f"are repeated samples of it, and there are too few values of "
            f"{code(unit['column'])} to count ({had}).",
            [
                f"Record at least {need} values of {code(unit['column'])} for each option of "
                f"{by}, in a mixed order (now: {had})."
            ],
        )
    if not conditions:
        if not ev["first"]:
            return _stop(
                "no_new_experiment",
                f"Nothing else that was recorded differs between the options of {by}, and no "
                "column groups the rows into larger units: the row-by-row comparison is all "
                "this sample can say.",
            )
        trial = ev["first"][0]
        return _settled(ev, _said(trial), trial)
    differing = names(conditions)
    verb = "differs" if len(conditions) == 1 else "differ"
    if ev["follow"]:
        step = ev["follow"][-1]
        said = _said(step["trial"])
        if said["state"] in (*_DECISIVE, "not_run"):
            return _settled(ev, said, step["trial"], _where(_counted(step)["where"]))
    need = int(recipe.COMPARE["min_units"])
    unit = facts["unit"]
    needed = f"the rule fixed beforehand needs {need} for each option"
    if unit["rows"]:
        # Rows that are each their own unit: no fewer than the table check asks.
        need = max(need, least)
        needed = f"rows compared one by one need {need} for each option, as in the table check"
    counted = _units(facts)
    if not facts["overlap"]:
        spans = "; ".join(
            f"{code(c['column'])}: "
            + ", ".join(f"{code(name)} at {span}" for name, span in c["spans"].items())
            for c in facts["conditions"]
        )
        if all(c.get("kind") == "order" for c in facts["conditions"]):
            # Only the order of recording separates the options.
            supply = (
                f"Record the options of {by} in a mixed order, so that none comes wholly "
                f"before or after another in {differing}. So far: {spans}."
            )
        else:
            supply = (
                f"Record at least {need} {counted} for each option of {by} with {differing} at "
                f"the same level, in a mixed order. So far: {spans}."
            )
        return _stop(
            "missing_data",
            f"{differing} {verb} between the options of {by}, and there are no rows where "
            f"every option was recorded alike ({spans}). Nothing in this sample can separate "
            f"{by} from {differing}.",
            [supply],
        )
    where = _where(facts["where"])
    asked = f"Whether {outcome} differs between the options of {by} where {where}"
    if facts["still"]:
        left = "; ".join(
            f"{code(c['column'])} still differs: {safe(c['how'])}" for c in facts["still"]
        )
        level = [c["column"] for c in facts["still"] if c.get("kind") not in ("order", "group")]
        timed = [c["column"] for c in facts["still"] if c.get("kind") == "order"]
        held = [c["column"] for c in facts["still"] if c.get("kind") == "group"]
        supply = f"Record {counted} of each option of {by} where {where}"
        if level:
            supply += f", with {names(level)} at the same level"
        if held:
            supply += f", with more than one option within each value of {names(held)}"
        if timed:
            supply += (
                f", in a mixed order: among those rows one option comes later than another "
                f"in {names(timed)}"
            )
        return _stop(
            "missing_data",
            f"Even where {where}, the options are not alike: {left}. Comparing those rows would "
            "still compare something else along with the option.",
            [supply + "."],
            not_run={"check": asked, "why": f"among the rows it would keep, {left}"},
        )
    split = facts.get("split") or {}
    if split.get("cut"):
        one = code(unit["column"])
        parts = f"only part of {split['cut']} of the {split['of']} values of {one}"
        return _stop(
            "missing_data",
            f"The rows where {where} are {parts} they belong to: {differing} changes within a "
            f"{one}. Comparing them would set one part of some against another part of others, "
            f"and whatever changes in the course of a {one} would go with the option.",
            [
                f"Record at least {need} whole values of {one} for each option of {by} where "
                f"{where}, or record as a column what changes in the course of a {one} (such "
                "as how far into it each row is)."
            ],
            not_run={"check": asked, "why": f"the rows it would keep are {parts}"},
        )
    if not unit["column"]:
        return _stop(
            "no_new_experiment",
            f"No column tells one unit of {place} from another, so no experiment can count "
            "units there.",
        )
    if len(facts["where"]) > MOST_KEEPS:
        why = (
            f"{len(facts['where'])} recorded columns differ between the options, and an "
            "experiment restricts "
            f"at most {MOST_KEEPS}"
        )
        return _stop(
            "no_new_experiment",
            f"{why[0].upper()}{why[1:]}: the matching rows cannot be written down as a check.",
            not_run={"check": asked, "why": why},
        )
    for entry in facts["where"]:
        values = entry.get("values")
        column = code(entry["column"])
        if not _listable(entry["column"]):
            return _stop(
                "no_new_experiment",
                f"The name of the column {column} has characters an experiment may not carry, "
                "so the matching rows cannot be written down as a check.",
                not_run={
                    "check": asked,
                    "why": f"the name of the column {column} has characters an experiment may "
                    "not carry",
                },
            )
        if values is not None and len(values) > MOST_VALUES:
            return _stop(
                "no_new_experiment",
                f"The options share {len(values)} values of {column}, and an experiment lists "
                f"at most {MOST_VALUES}: the matching rows cannot be written down as a check.",
                not_run={
                    "check": asked,
                    "why": f"the options share {len(values)} values of {column}, and an "
                    f"experiment lists at most {MOST_VALUES}",
                },
            )
        if values is not None and not all(_listable(value) for value in values):
            return _stop(
                "no_new_experiment",
                f"A value of {column} that the options share has characters an experiment may "
                "not carry, so the matching rows cannot be written down as a check.",
                not_run={
                    "check": asked,
                    "why": f"a shared value of {column} has characters an experiment may not carry",
                },
            )
    signature = _signature(ev, "" if unit["rows"] else unit["column"], facts["where"])
    if signature in tried:
        before = tried[signature]
        if ev["follow"]:
            said = _said(ev["follow"][-1]["trial"])
            return {
                **_settled(ev, said, ev["follow"][-1]["trial"], where),
                "suppressed": {
                    "check": asked,
                    "why": f"It would compare the same rows by the same units as {before}: "
                    "running it again could only repeat that result, or look for a better one.",
                },
            }
        return _stop(
            "no_new_experiment",
            f"The rows where {where} were already compared by {before}, and each row is its "
            "own unit there: a second count of the same rows would add nothing.",
            suppressed={
                "check": asked,
                "why": f"It would compare the same rows, each its own unit, as {before} did.",
            },
        )
    sizes = unit["per_option"]
    if min(sizes.values(), default=0) < need:
        had = " and ".join(f"{code(name)} {count}" for name, count in sizes.items())
        return _stop(
            "missing_data",
            f"Where {where} there are too few {counted} to count ({had}; {needed}), so the "
            "check was not run"
            + ("." if unit["rows"] else ": it could only have come back inconclusive."),
            [
                f"Record at least {_more(facts, need)} ({counted}) where {where}, in a mixed "
                f"order. {need} are needed for each option, and there are {had}."
            ],
            not_run={"check": asked, "why": f"too few {counted} where {where} ({had})"},
        )
    if sum(sizes.values()) > MOST_UNITS:
        why = (
            f"there are {sum(sizes.values())} {counted} where {where}, and an experiment "
            f"counts at most {MOST_UNITS}"
        )
        return _stop(
            "no_new_experiment",
            f"{why[0].upper()}{why[1:]}: the check cannot be run on this sample as it is.",
            not_run={"check": asked, "why": why},
        )
    if facts.get("unreadable"):
        cells = facts["unreadable"]
        some = "1 cell" if cells == 1 else f"{cells} cells"
        return _stop(
            "missing_data",
            f"{some} of {outcome} in {place} hold something that is not a number, and an "
            "experiment takes a column of numbers only.",
            [f"Correct what is not a number in {outcome} ({some} in {place}), or leave it empty."],
            not_run={"check": asked, "why": f"{some} of {outcome} hold what is not a number"},
        )
    if asks is None:
        return {"kind": "check", "check": asked}
    return {"kind": "check", "design": _design(ev, asks, number, asked)}


def _design(ev: Row, asks: list[str], number: int, asked: str) -> Row:
    """The follow-up check for one comparison, with everything that is fixed
    before it runs: the experiment, what prompted it, what it would resolve,
    what else was considered, and which outcomes would change the decision."""
    facts, matched = ev["facts"], ev["matched"]
    by, outcome, unit = ev["by"], ev["outcome"], facts["unit"]["column"]
    conditions = [c["column"] for c in facts["conditions"]]
    differing = names(conditions)
    verb = "differs" if len(conditions) == 1 else "differ"
    where = _where(facts["where"])
    plain = " and ".join(
        f"`{w['column']}` is one of the values every option has"
        if "values" in w
        else f"`{w['column']}` is between {w['low']:g} and {w['high']:g}"
        for w in facts["where"]
    )
    same = _same_rows(ev)
    ahead = _clear(matched) if same else ""
    if ahead:
        prediction = {
            "direction": "lower",
            "option": ahead,
            "text": f"Row by row within these rows `{ahead}` had the lower `{outcome}`. If that "
            f"is more than rows of one `{unit}` resembling each other, it holds for whole "
            f"`{unit}`s too.",
        }
    else:
        prediction = {
            "direction": "either",
            "text": f"One option has the lower `{outcome}` when each `{unit}` is counted once "
            "within these rows. Nothing seen so far says which, so either counts.",
        }
    keeps = [
        {"op": "among", "file": ev["file"], "column": w["column"], "values": list(w["values"])}
        if "values" in w
        else {
            "op": "within",
            "file": ev["file"],
            "column": w["column"],
            "low": w["low"],
            "high": w["high"],
        }
        for w in facts["where"]
    ]
    spec = {
        "language": recipe.RESTRICTED,
        "id": f"round-{number}-matched",
        "ask": recipe.sentence(asks, by, outcome),
        "question": f"Counting each `{unit}` once, only where {plain}: does one option of "
        f"`{by}` have a lower `{outcome}` than the others?",
        "unit": unit,
        "steps": [
            *keeps,
            {"op": "label", "as": "g", "file": ev["file"], "column": by},
            {"op": "value", "as": "y", "file": ev["file"], "column": outcome, "reduce": "median"},
            {"op": "compare", "by": "g", "y": "y"},
        ],
        "prediction": prediction,
        "decide": dict(recipe.COMPARE),
        "controls": list(recipe.CONTROLS),
    }
    hows = "; ".join(f"{code(c['column'])}: {safe(c['how'])}" for c in facts["conditions"])
    source = (
        f"{code(ev['recorded_check'])} found" if ev["recorded"] is not None else "The table shows"
    )
    prompted = [
        f"{source} that {differing} {verb} between the options of "
        f"{code(by)} on all rows ({hows}), so a difference in {code(outcome)} there could be "
        "its doing."
    ]
    for trial in ev["first"]:
        state = _said(trial)["state"].replace("_", " ")
        prompted.append(
            f"The experiment {code(trial['id'])} counted each {code(trial['spec']['unit'])} once "
            f"on all rows ({state}), so it cannot separate {code(by)} from {differing}."
        )
    if same:
        prompted.append(
            f"{code(ev['matched_check'])} compared the {matched['kept']} matching rows one by "
            f"one, but every row of one {code(unit)} has the same option: those rows are "
            "repeated samples."
        )
    elif ev["matched_check"] and matched is None:
        prompted.append(
            f"{code(ev['matched_check'])} could not compare matching rows "
            f"({safe(ev['matched_detail'])})."
        )
    sizes = " and ".join(
        f"{code(name)} {count}" for name, count in facts["unit"]["per_option"].items()
    )
    considered: list[Row] = [
        {
            "name": f"Compare the options per {code(unit)}, only where {where}",
            "chosen": True,
            "why": f"It is the comparison in this sample in which {differing} is alike for "
            f"every option. {facts['kept']} of {facts['rows']} rows remain ({sizes} "
            f"{_units(facts)}), which the rule fixed beforehand can count.",
        },
        {
            "name": "Go by the result on all rows",
            "chosen": False,
            "why": f"{differing} {verb} between the options there, so a difference could be "
            "its doing and not the option's.",
        },
    ]
    if not facts["unit"]["rows"]:
        considered.append(
            {
                "name": f"Count the rows instead of each {code(unit)}",
                "chosen": False,
                "why": f"Every row of one {code(unit)} has the same option. The rows are "
                "repeated samples of it, and counting them would make chance look like "
                "evidence.",
            }
        )
    considered.append(
        {
            "name": "Keep a narrower or a wider range of rows",
            "chosen": False,
            "why": "The rows kept are where the options overlap, worked out from the "
            "conditions alone. Choosing another range after seeing the numbers would be "
            "choosing the rows by the answer.",
        }
    )
    if len(conditions) > 1:
        considered.append(
            {
                "name": "Match on only some of the columns that differ",
                "chosen": False,
                "why": "The others would still differ between the options.",
            }
        )
    considered.append(
        {
            "name": "Ask for a trial under the same conditions",
            "chosen": False,
            "why": "It is the stronger test, and it needs the person. It stays the next step "
            "if this check cannot settle it.",
        }
    )
    decide = spec["decide"]
    bar = (
        f"lower in at least {decide['strength']:.0%} of the pairings of two {_units(facts)}, with "
        f"fewer than {decide['chance']:.0%} of {decide['shuffles']} shuffles doing as well and "
        "the controls passing"
    )
    would = (
        [
            f"If {code(ahead)} is {bar}: prefer {code(ahead)}, for these rows only.",
            "If another option is clearly lower instead: the rows and the units disagree, and "
            "no option is preferred.",
        ]
        if ahead
        else [f"If one option is {bar}: prefer it, for these rows only."]
    )
    would += [
        f"If chance does as well: no option is preferred, and a difference seen on all rows is "
        f"not seen where {differing} is alike.",
        "If an option moved with the order of recording, or an effect planted on purpose "
        "cannot be found: nothing is concluded from it.",
    ]
    return {
        "place": {"file": ev["file"], "by": by, "outcome": outcome},
        "spec": spec,
        "check": asked,
        "prompted_by": " ".join(prompted),
        "uncertainty": f"{asked}, counting each {code(unit)} once. On all rows it cannot be "
        f"told from the effect of {differing}.",
        "considered": considered,
        "would_change": would,
    }


def _binding(design: Row, trial: Row, facts: Row) -> Row:
    """What a verdict is about: the question, the options, the rows and the units."""
    measure = trial["measure"] if trial["status"] == "observed" else None
    if measure and measure.get("population"):
        options = sorted(str(group["name"]) for group in measure["groups"])
        population = measure["population"]
        per_option = {str(group["name"]): group["units"] for group in measure["groups"]}
    else:
        options = list(facts["options"])
        population = {
            "file": facts["file"],
            "rows": facts["rows"],
            "kept": facts["kept"],
            "where": facts["where"],
        }
        per_option = dict(facts["unit"]["per_option"])
    units: Row = {"column": trial["spec"]["unit"], "per_option": per_option}
    if facts["unit"]["rows"]:
        units["rows"] = True
    return {
        "question": design["spec"]["question"],
        "options": options,
        "population": population,
        "units": units,
    }


def _surprise(ev: Row, trial: Row, said: Row) -> str:
    """What the round showed that the evidence before it did not suggest."""
    if trial["status"] != "observed":
        return ""
    conditions = names(_conditions(ev))
    by, outcome = code(ev["by"]), code(ev["outcome"])
    raw = str((ev["recorded"] or {}).get("lowest") or "")
    level = (ev["recorded"] or {}).get("level")
    seen = str(trial["measure"].get("direction") or "")
    if said["state"] == "supported":
        if raw and not level and raw != seen:
            return (
                f"On all rows {code(raw)} had the lower {outcome}. Where {conditions} is alike, "
                f"{code(seen)} has. The difference on all rows went with {conditions}, not with "
                f"{by}."
            )
        return f"No surprise: the same option is lower on all rows and where {conditions} is alike."
    if said["state"] == "contradicted":
        return (
            f"Row by row the matching rows had one option lower; counted once per unit, "
            f"{code(seen)} is. The rows and the units disagree."
        )
    if said["state"] in ("not_shown", "inconclusive") and raw and not level:
        return (
            f"On all rows {code(raw)} had the lower {outcome}. Where {conditions} is alike that "
            f"difference does not show clearly: it may have been {conditions}, or chance."
        )
    return ""


# ---- the loop ---------------------------------------------------------------------------------


def run(
    asks: list[str],
    files: dict[str, bytes],
    checks: list[Row],
    rows: list[Row],
    trials: list[Row],
    *,
    rounds: int = ROUNDS,
    seconds: float = SECONDS,
    checks_left: int = 0,
    max_checks: int = 0,
    say: Callable[[str], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    time_limit: float = lab.TIME_LIMIT,
) -> Row:
    """Go round until there is nothing more this sample can settle, or a limit
    is reached. Returns the record of what was tried: every round with what
    prompted it, the experiment, its verdict and what it changed; what was
    suppressed or not run and why; and why the loop stopped.

    The seconds are shared: they are looked at before a round, after its
    validation and after the cell was verified, and the run gets what is left.
    A stage that has begun is finished, so a round can end a little late. One cut
    off before its run is recorded as stopped by the budget, and nothing is
    concluded from it; one whose run had finished keeps its result."""
    tell = say or (lambda line: None)
    began = clock()
    tables_found = recipe.tables(files)
    facts: list[Row] = []
    for ev in _evidence(checks, rows, trials, [], []):
        found = structure(tables_found, ev["file"], ev["by"], ev["outcome"])
        if found is not None:
            facts.append(found)
    done: list[Row] = []
    suppressed: list[Row] = []
    not_run: list[Row] = []
    noted: set[str] = set()
    halt: Row | None = None
    used = 0
    number = 0
    while True:
        number += 1
        evs = _evidence(checks, rows, trials, done, facts)
        tried = _tried(evs)
        outcomes = [_propose(ev, tried, number, asks) for ev in evs]
        for outcome in outcomes:
            for kind, kept in (("suppressed", suppressed), ("not_run", not_run)):
                entry = outcome.get(kind)
                if entry and f"{kind}:{entry['check']}" not in noted:
                    noted.add(f"{kind}:{entry['check']}")
                    kept.append({"round": number, **entry})
                    tell(f"Round {number}: not run. {entry['why']}")
        pending = [
            (ev, o["design"]) for ev, o in zip(evs, outcomes, strict=True) if o["kind"] == "check"
        ]
        if not pending or any(_ends(o) for o in outcomes):
            # Nothing left to run, or a round was refused or cut off: no more is tried.
            for _, waiting in pending:
                not_run.append(
                    {"round": number, "check": waiting["check"], "why": "the rounds had ended"}
                )
            break
        ev, design = pending[0]
        short = ""
        if len(done) >= rounds:
            short = (
                f"The limit of {rounds} round{'' if rounds == 1 else 's'} was reached with a "
                "check still to run. Run again with a higher --max-rounds."
            )
        elif used >= checks_left:
            short = (
                f"The first pass and the rounds together used all {max_checks} checks this "
                "investigation may run, with a check still to run. Run again with a higher "
                "--max-checks."
            )
        elif clock() - began >= seconds:
            short = (
                f"The {seconds:g} s that all rounds share were used up with a check still to "
                "run. Run again with a higher --iterate-seconds."
            )
        if short:
            halt = _stop("budget", short, [short.split(". ", 1)[1]])
            for _, waiting in pending:
                not_run.append(
                    {"round": number, "check": waiting["check"], "why": "the budget ran out first"}
                )
            break
        before = decision(ev)
        tell(f"Round {number}: {design['uncertainty']}")
        trial = lab.attempt(
            design["spec"],
            asks,
            files,
            time_limit,
            tell,
            left=lambda: seconds - (clock() - began),
        )
        used += 1
        said = trial["verdict"]
        step: Row = {
            "round": number,
            "place": design["place"],
            "prompted_by": design["prompted_by"],
            "uncertainty": design["uncertainty"],
            "considered": design["considered"],
            "would_change": design["would_change"],
            "trial": trial,
            "binding": _binding(design, trial, ev["facts"]),
            "found": said["text"],
            "surprise": _surprise(ev, trial, said),
        }
        after = decision({**ev, "follow": [*ev["follow"], step]})
        changed = (before["prefer"], before["state"]) != (after["prefer"], after["state"])
        step["decision"] = {
            "before": before,
            "after": after,
            "changed": changed,
            "text": f"Before: {_decided(before)}. After: {_decided(after)}.",
        }
        done.append(step)
        if changed:
            tell(f"    → changes the decision: {step['decision']['text']}")
    final = closing(_evidence(checks, rows, trials, done, facts), halt)
    return {
        "version": 1,
        "budget": {"rounds": rounds, "checks": checks_left, "seconds": seconds},
        "used": {"rounds": len(done), "checks": used, "seconds": round(clock() - began, 3)},
        "questions": facts,
        "rounds": done,
        "suppressed": suppressed,
        "not_run": not_run,
        "halt": halt,
        "stop": final["stop"],
        "needs": final["needs"],
        "decisions": final["decisions"],
        "uncertainties": final["uncertainties"],
        "next_check": final["next_check"],
    }


def closing(evs: list[Row], halt: Row | None) -> Row:
    """Where things stand after the rounds, worked out from the evidence alone:
    why there is no further check, what a person has to supply, what each round
    changed, what is decided and what is not. ``halt`` is the limit that ended
    the loop with a check still to run, if one did: the only part that is a fact
    about the run and not about the evidence.

    The run and a replay of its record both end here, so they say the same."""
    number = 1 + max((step["round"] for ev in evs for step in ev["follow"]), default=0)
    tried = _tried(evs)
    outs = [_propose(ev, tried, number) for ev in evs]
    stops = [out for out in outs if out["kind"] == "stop"]
    waiting = [out for out in outs if out["kind"] == "check"]
    if waiting and not any(_ends(stop) for stop in stops):
        stops.append(
            halt
            or _stop(
                "budget",
                "A check was still to run when the rounds ended.",
                ["Run again with --iterate."],
            )
        )
    if not stops:
        stops = [
            _stop(
                "no_new_experiment",
                "The first pass compared no options in a table, so there is no decision a "
                "follow-up check could test.",
            )
        ]
    reason = min((stop["reason"] for stop in stops), key=_ORDER.index)
    ordered = sorted(stops, key=lambda stop: stop["reason"] != reason)
    needs = list(dict.fromkeys(need for stop in ordered for need in stop["needs"]))
    decisions = [decision(ev) for ev in evs]
    steps: list[Row] = []
    for ev in evs:
        for place, step in enumerate(ev["follow"]):
            said = _said(step["trial"])
            before = decision({**ev, "follow": ev["follow"][:place]})
            after = decision({**ev, "follow": ev["follow"][: place + 1]})
            steps.append(
                {
                    "round": step["round"],
                    "state": said["state"],
                    "found": said["text"],
                    "surprise": _surprise(ev, step["trial"], said),
                    "changed": (before["prefer"], before["state"])
                    != (after["prefer"], after["state"]),
                    "text": f"Before: {_decided(before)}. After: {_decided(after)}.",
                }
            )
    return {
        "stop": {
            "reason": reason,
            "text": " ".join(
                dict.fromkeys(stop["text"] for stop in stops if stop["reason"] == reason)
            ),
        },
        "needs": needs,
        "next_check": needs[0] if needs else next((s["then"] for s in stops if s["then"]), ""),
        "decisions": decisions,
        "uncertainties": _uncertain(evs, decisions),
        "rounds": sorted(steps, key=lambda step: step["round"]),
    }


def idle(why: str) -> Row:
    """The record of a loop that had nothing to work on."""
    return {
        "version": 1,
        "budget": {"rounds": 0, "checks": 0, "seconds": 0.0},
        "used": {"rounds": 0, "checks": 0, "seconds": 0.0},
        "questions": [],
        "rounds": [],
        "suppressed": [],
        "not_run": [],
        "halt": None,
        "stop": {"reason": "no_new_experiment", "text": why},
        "needs": [],
        "decisions": [],
        "uncertainties": [],
        "next_check": "",
    }


def _uncertain(evs: list[Row], decisions: list[Row]) -> list[str]:
    """What is still not known about each comparison, after everything."""
    out: list[str] = []
    for ev, found in zip(evs, decisions, strict=True):
        by, outcome = code(ev["by"]), code(ev["outcome"])
        conditions = _conditions(ev)
        if found["state"] == "open":
            out.append(f"Which option of {by} has the lower {outcome}: {found['why']}")
        elif conditions and ev["follow"]:
            kept_where = _counted(ev["follow"][-1])["where"]
            where = _where(kept_where)
            out.append(
                f"Whether {code(found['prefer'])} is also lower outside the rows where {where}: "
                "the options were not recorded alike there."
            )
            ranged = [entry["column"] for entry in kept_where if "values" not in entry]
            if ranged:
                out.append(
                    f"Within those rows {names(ranged)} is alike in range, not equal row for "
                    "row: a small difference inside the range is not ruled out."
                )
            if _same_rows(ev):
                out.append(
                    f"Round {ev['follow'][-1]['round']} counted the same rows that "
                    f"{code(ev['matched_check'])} compared one by one. It corrects how they are "
                    "counted, and is not a second, independent confirmation."
                )
        if found["state"] == "rows_only" and found["prefer"]:
            out.append(
                f"The preference for {code(found['prefer'])} rests on rows compared one by one, "
                "with no control for chance or for the order of recording."
            )
        if found["prefer"]:
            out.append(
                f"Whether changing {by} on purpose changes {outcome}: only a trial can show that."
            )
    return list(dict.fromkeys(out))


# ---- what the rounds change in the analysis ---------------------------------------------------


def _first_line(text: str) -> str:
    return text.split(" Withheld:")[0].split(" Withdrawn:")[0].rstrip()


def unused(iteration: Row) -> Row:
    """What an analysis says of the rounds when there was nothing to compare."""
    return {
        "stop": dict(iteration.get("stop") or {}),
        "needs": [],
        "next_check": "",
        "decisions": [],
        "uncertainties": [],
        "rounds": [],
        "do_not_claim": [],
    }


def apply(
    analysis: Row, checks: list[Row], rows: list[Row], trials: list[Row], iteration: Row
) -> None:
    """Hold the analysis of the first pass against the rounds, in place.

    Everything is worked out again from what the record holds: the measures of
    the table checks, the experiments with their numbers, and what the loop
    read from the tables. A verdict stored in the record is not used.
    """
    done: list[Row] = iteration.get("rounds") or []
    evs = _evidence(checks, rows, trials, done, iteration.get("questions") or [])
    # With nothing compared, only why the loop had nothing to do is kept.
    final = closing(evs, iteration.get("halt")) if evs else unused(iteration)
    decisions = final["decisions"]
    advice = analysis["recommendation"]
    ways = {way["id"]: way for way in analysis["alternatives"]}
    listed = {entry["id"]: entry for entry in analysis.get("experiments") or []}
    avoid: list[str] = []
    notes: list[str] = []
    earned: list[str] = []
    lost = False
    # The approaches that rest on a comparison the rounds bear on, and those
    # that a first-pass experiment on an unconfounded comparison did not bear out.
    touched: set[str] = set()
    unsound: set[str] = set()
    for ev in evs:
        resting = set(ev["ways"]) | {
            way["id"]
            for way in analysis["alternatives"]
            if any(_key(m) == _key(ev) for m in way.get("compared") or [])
        }
        if _conditions(ev):
            touched |= resting
        elif ev["first"] and _said(ev["first"][0])["state"] != "supported":
            unsound |= resting
    for ev, found in zip(evs, decisions, strict=True):
        conditions = _conditions(ev)
        if not conditions:
            continue
        by, outcome = code(ev["by"]), code(ev["outcome"])
        differing = names(conditions)
        verb = "differs" if len(conditions) == 1 else "differ"
        for trial in ev["first"]:
            entry = listed.get(trial["id"])
            if entry is not None:
                entry["confounded_by"] = list(conditions)
                if entry["state"] == "supported":
                    # Not to be built on: what it counted goes with something else too.
                    entry["state"] = "withheld"
                    entry["text"] = (
                        f"Withheld: {differing} {verb} between the options on the rows it "
                        f"counted, so this is not a result about {by}. What it counted: "
                        f"{entry['text']}"
                    )
            avoid.append(
                f"The result of {code(trial['id'])} on all rows as a result about {by}: "
                f"{differing} {verb} between the options there."
            )
        confounded = (
            f"On all rows {differing} {verb} between the options of {by}, so a difference in "
            f"{outcome} there cannot be put down to {by}."
        )
        if any(_said(t)["state"] == "supported" for t in ev["first"]):
            confounded += (
                f" The experiment on all rows cannot separate {by} from {differing}: what it "
                f"supports is not a result about {by}."
            )
        if not ev["follow"]:
            if found["state"] == "rows_only":
                continue  # the matched rows were compared one by one, and that stands
            notes.append(f"No option of {by} can be preferred. {confounded}")
            lost = True
            continue
        step = ev["follow"][-1]
        trial = step["trial"]
        said = _said(trial)
        population = _counted(step)
        where = _where(population["where"])
        unit = code(trial["spec"]["unit"])
        number = step["round"]
        analysis["experiments"].append(
            {
                "id": trial["id"],
                "question": trial["spec"].get("question", ""),
                "state": said["state"],
                "text": said["text"],
                "next": said["next"],
                "round": number,
            }
        )
        exact = bool(
            ev["matched"]
            and ev["matched"].get("matched_on") == [w["column"] for w in population["where"]]
            and ev["matched"].get("kept") == population["kept"]
        )
        stands_in = ev["matched"] is None and bool(ev["matched_check"])
        agrees = said["state"] == "supported" and (
            not exact or not _clear(ev["matched"]) or _clear(ev["matched"]) == found["prefer"]
        )
        for ident in ev["ways"]:
            way = ways.get(ident)
            if way is None or not (exact or stands_in):
                continue
            if way["status"] not in ("consistent", "withdrawn", "untested"):
                continue  # its own table check failed: a round does not repair that
            base = _first_line(str(way.get("evidence", "")))
            if stands_in:
                base = (
                    f"The table check could not match rows ({safe(ev['matched_detail'])}). "
                    f"Round {number} matched {differing} only."
                )
            if agrees:
                way["evidence"] = (
                    f"{base} Round {number} counted each {unit} once in the rows where {where}, "
                    f"and {code(found['prefer'])} had the lower {outcome}."
                )
                earned.append(ident)
            else:
                state = said["state"].replace("_", " ")
                way["status"] = "withdrawn"
                way["evidence"] = (
                    f"{base} Withheld: round {number} counted each {unit} once in the rows "
                    f"where {where}: {state}."
                )
        if said["state"] == "supported":
            notes.append(
                f"Prefer {code(found['prefer'])}, only where {where} "
                f"({population['kept']} of {population['rows']} rows in {code(ev['file'])}). "
                f"{said['text']} {confounded} Round {number} is what settled it."
            )
            avoid.append(
                f"That {code(found['prefer'])} has the lower {outcome} outside the rows where "
                f"{where}: the options were not recorded alike outside them."
            )
        else:
            lost = True
            ran = said["state"] != "not_run"
            notes.append(
                f"No option of {by} can be preferred{'' if ran else ' yet'}. {confounded} "
                f"Round {number} "
                + ("compared" if ran else "would have compared")
                + f" the options only where {where}: {said['text']}"
            )
        before, after = decision({**ev, "follow": ev["follow"][:-1]}), found
        if (before["prefer"], before["state"]) != (after["prefer"], after["state"]):
            analysis["changed"].append(
                {
                    "kind": "iteration",
                    "check": trial["id"],
                    "text": f"Round {number}: "
                    f"{safe(_surprise(ev, trial, said) or said['text'], 600)} "
                    f"Before: {_decided(before)}. After: {_decided(after)}.",
                    "checks": [trial["id"]],
                }
            )
    if notes and advice["alternative"] is not None and advice["alternative"] not in touched:
        # The recommendation rests on something the rounds did not bear on.
        analysis["unknowns"] += notes
    elif notes:
        # An approach is recommended only when every comparison it rests on was
        # borne out, each by its own experiment, and nothing was withheld.
        held = [] if lost else [i for i in dict.fromkeys(earned) if i not in unsound]
        pick = next((way for way in analysis["alternatives"] if way["id"] in held), None)
        if pick is not None:
            pick["status"] = "consistent"
            advice.update(
                alternative=pick["id"],
                text=f"{safe(pick['name'])}. " + " ".join(notes),
                checks=list(dict.fromkeys([*pick.get("observed", []), *advice.get("checks", [])])),
            )
            measure = next(
                (ev["matched"] for ev in evs if pick["id"] in ev["ways"] and ev["matched"]), None
            )
            keep = ("file", "outcome", "by", "rows", "kept", "matched_on", "groups")
            more = ("lowest", "highest", "apart", "pairs", "pairs_lower")
            analysis["result"] = {k: measure[k] for k in (*keep, *more)} if measure else None
        else:
            for ident in dict.fromkeys(earned):
                if ident in ways and ways[ident]["status"] != "consistent":
                    ways[ident]["evidence"] += " Another comparison it rests on is still open."
            advice.update(alternative=None, text=" ".join(notes))
            analysis["result"] = None
    analysis["unknowns"] += [
        text for text in final["uncertainties"] if text not in analysis["unknowns"]
    ]
    if final["next_check"]:
        analysis["next_check"] = final["next_check"]
    analysis["iteration"] = {**final, "do_not_claim": list(dict.fromkeys(avoid))}


# ---- for the planning helper, and for the page ------------------------------------------------


def handoff(record: Row) -> Row:
    """The loop's outcome as data, for whoever writes the plan. What was
    concluded comes from the analysis, which works it out again from the
    record; only what was done (the rounds, what was not run) is read as it
    was recorded."""
    iteration, final = record["iteration"], record["analysis"]["iteration"]
    worked = {step["round"]: step for step in final["rounds"]}
    return {
        "rounds": [
            {
                "round": step["round"],
                "question": step["binding"]["question"],
                "state": worked[step["round"]]["state"],
                "population": _where(_counted(step)["where"]),
                "units": step["binding"]["units"],
                "changed": worked[step["round"]]["changed"],
                "decision": worked[step["round"]]["text"],
                "surprise": worked[step["round"]]["surprise"],
            }
            for step in iteration["rounds"]
            if step["round"] in worked
        ],
        "decisions": [
            {k: d[k] for k in ("question", "prefer", "state", "scope", "why")}
            for d in final["decisions"]
        ],
        "stop": final["stop"],
        "needs": final["needs"],
        "suppressed": [entry["why"] for entry in iteration["suppressed"]],
        "not_run": [f"{entry['check']}: {entry['why']}" for entry in iteration["not_run"]],
        "uncertainties": final["uncertainties"],
        "next_check": final["next_check"] or record["analysis"]["next_check"],
    }


def story(record: Row) -> list[str]:
    """How the investigation went, for a person: what the first pass left, each
    round with what prompted it and what it changed, and why it stopped."""
    iteration = record.get("iteration")
    if not iteration:
        return []
    budget, used = iteration["budget"], iteration["used"]
    final = record["analysis"]["iteration"]
    worked = {step["round"]: step for step in final["rounds"]}
    out = [
        "## How the investigation went",
        "",
        f"Iterative mode. Allowed after the first pass: {budget['rounds']} "
        f"round{'' if budget['rounds'] == 1 else 's'}, {budget['checks']} more "
        f"check{'' if budget['checks'] == 1 else 's'} and {budget['seconds']:g} s in all. Used: "
        f"{used['rounds']} round{'' if used['rounds'] == 1 else 's'}, {used['checks']} "
        f"check{'' if used['checks'] == 1 else 's'}, {used['seconds']:.1f} s. Each follow-up "
        "check is an experiment in the same closed language, read by the validator and run in "
        "the same verified cell; nothing was fetched and no model was used.",
        "",
    ]
    evs = _evidence(
        record["checks"],
        record["observations"],
        record.get("experiments") or [],
        [],
        iteration["questions"],
    )
    for ev in evs:
        out.append(f"**First pass.** {_first_pass(ev)}")
        out.append("")
    for step in iteration["rounds"]:
        if step["round"] not in worked:
            continue
        trial = step["trial"]
        said = _said(trial)
        now = worked[step["round"]]
        binding = step["binding"]
        population = _counted(step)
        units = binding["units"]
        counted = ", ".join(f"{code(name)} {count}" for name, count in units["per_option"].items())
        state = said["state"].replace("_", " ").capitalize()
        out += [
            f"**Round {step['round']}.** {safe(binding['question'], 500)}",
            "",
            f"- What prompted it: {step['prompted_by']}",
            f"- What it would resolve: {step['uncertainty']}",
            f"- Chosen: {step['considered'][0]['name']}. {step['considered'][0]['why']}",
            "- Considered and not done: "
            + " ".join(f"{c['name']}: {c['why']}" for c in step["considered"] if not c["chosen"]),
            "- What would change the decision: " + " ".join(step["would_change"]),
            f"- Population and units: {population['kept']} of {population['rows']} rows of "
            f"{code(population['file'])}, those where {_where(population['where'])}; each "
            f"{code(units['column'])} counted once ({counted}).",
            f"- Found (experiment {code(trial['id'])}, shown below): **{state}.** {said['text']}",
        ]
        if now["surprise"]:
            out.append(f"- What was unexpected: {now['surprise']}")
        out.append(f"- Decision: {now['text']}" + ("" if now["changed"] else " Unchanged."))
        out.append("")
    for entry in iteration["suppressed"]:
        out += [f"**Suppressed in round {entry['round']}.** {entry['check']}. {entry['why']}", ""]
    for entry in iteration["not_run"]:
        out += [f"**Not run.** {entry['check']}: {entry['why']}.", ""]
    stop = final["stop"]
    out += [f"**Stopped: {STOPS[stop['reason']]}.** {stop['text']}", ""]
    decided = final["decisions"]
    for found in decided:
        out.append(f"- {found['question']} {_decided(found)[0].upper()}{_decided(found)[1:]}.")
    if decided:
        out.append("")
    if final["needs"]:
        out.append("**What a person needs to supply:** " + " ".join(final["needs"]))
        out.append("")
    out.append(
        "**Still uncertain:** " + (" ".join(final["uncertainties"]) or "Nothing was recorded.")
    )
    out += ["", f"**Smallest next check:** {record['analysis']['next_check']}", ""]
    return out


def _first_pass(ev: Row) -> str:
    """What the first pass tried and found for one comparison, in a few sentences."""
    by, outcome = code(ev["by"]), code(ev["outcome"])
    recorded = ev["recorded"]
    if recorded is None and ev["facts"] is None:
        return f"The options of {by} could not be compared in {code(ev['file'])}."
    conditions = _conditions(ev)
    ahead = _clear(recorded)
    if recorded is None:
        told = (
            f"{names(conditions)} differ{'s' if len(conditions) == 1 else ''} between the "
            f"options of {by}."
            if conditions
            else f"Nothing else that was recorded differs between the options of {by}."
        )
        why = (
            f"{code(ev['recorded_check'])} did not compare all the rows "
            f"({safe(ev['recorded_detail']) or 'it was not run'})."
            if ev["recorded_check"]
            else "No check compared all the rows."
        )
        parts = [f"{why} In the table, {told[0].lower() if not conditions else told[0]}{told[1:]}"]
    else:
        parts = [
            f"{code(ev['recorded_check'])} compared {outcome} between the options of {by} on all "
            f"{recorded['rows']} rows: "
            + (
                f"{code(ahead)} was clearly lower"
                if ahead
                else f"{code(recorded['lowest'])} was lower, not clearly"
                if not recorded.get("level")
                else "the options were level"
            )
            + (
                f", but {names(conditions)} differ{'s' if len(conditions) == 1 else ''} "
                "between the options."
                if conditions
                else f", but every row of one {code(ev['facts']['unit']['column'])} has the same "
                "option: the rows are repeated samples."
                if _repeated(ev)
                else ", and nothing else that was recorded differs."
            )
        ]
    matched = ev["matched"]
    if matched is not None and matched.get("matched_on"):
        ahead = _clear(matched)
        parts.append(
            f"{code(ev['matched_check'])} compared the {matched['kept']} rows where "
            f"{names(matched['matched_on'])} match, one by one: "
            + (
                f"{code(ahead)} was clearly lower."
                if ahead
                else "no clear difference."
                if matched.get("enough")
                else "too few rows."
            )
        )
    elif ev["matched_check"] and matched is None:
        parts.append(
            f"{code(ev['matched_check'])} could not compare matching rows "
            f"({safe(ev['matched_detail'])})."
        )
    for trial in ev["first"]:
        state = _said(trial)["state"].replace("_", " ")
        line = (
            f"The experiment {code(trial['id'])} counted each {code(trial['spec']['unit'])} once "
            f"on all rows: {state}."
        )
        if conditions:
            line += f" It cannot separate {by} from {names(conditions)}."
        parts.append(line)
    return " ".join(parts)
