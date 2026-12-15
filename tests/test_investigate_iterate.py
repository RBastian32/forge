"""Iterative discovery: after the first pass, a bounded loop designs the next check from
what was observed, validates it, runs it, and records what it changed.

Every table here is fictional and built per test. A racing sample, a cache
benchmark and a garden go through the same code: nothing in the package knows
any of them. Tests that run an experiment need the confinement this machine can
verify; the tests of the validator, the interpreter and the refusals run anywhere.
"""

from __future__ import annotations

import copy
import csv
import json
import random
import time
from pathlib import Path
from typing import Any

import pytest
from test_investigate_lab import needs_cell

from forge import cli, discovery
from forge.discovery import (
    cell,
    compare,
    iterate,
    lab,
    machine,
    recipe,
    report,
    triage,
    vet,
)

RACE = (
    "Build a personal race engineer for Le Mans Ultimate. Track lap times, setups and telemetry. "
    "Compare setup changes between stints and test if I actually get faster."
)
CACHE = (
    "Which cache policy gives a lower response time across my benchmark runs? I tried lru and fifo."
)
GARDEN = "Which mulch gives a lower weed count in my beds? I tried straw and bark."

# One (option, condition) per block, in the order of recording. In NARROW the
# options share two levels of the condition (40 and 45), four blocks each.
NARROW = [
    ("A", 40),
    ("B", 40),
    ("B", 15),
    ("A", 70),
    ("B", 45),
    ("A", 45),
    ("A", 75),
    ("B", 10),
    ("A", 40),
    ("B", 40),
    ("B", 20),
    ("A", 80),
    ("B", 45),
    ("A", 45),
    ("A", 70),
    ("B", 15),
]
NO_OVERLAP = [
    ("A", 60),
    ("B", 10),
    ("B", 20),
    ("A", 70),
    ("B", 15),
    ("A", 80),
    ("A", 65),
    ("B", 25),
    ("A", 75),
    ("B", 5),
]
TOO_FEW = [
    ("A", 40),
    ("B", 40),
    ("B", 15),
    ("A", 70),
    ("B", 45),
    ("A", 45),
    ("A", 75),
    ("B", 10),
    ("A", 85),
    ("B", 25),
    ("B", 20),
    ("A", 80),
    ("B", 5),
    ("A", 65),
    ("A", 70),
    ("B", 15),
]
# Both options have rows from 40 to 50, but one sits at the bottom of that
# range and the other at the top: the shared range does not make them alike.
RESIDUAL = [
    ("A", 40),
    ("B", 46),
    ("B", 15),
    ("A", 70),
    ("B", 47),
    ("A", 41),
    ("A", 75),
    ("B", 10),
    ("A", 42),
    ("B", 48),
    ("B", 20),
    ("A", 80),
    ("B", 49),
    ("A", 43),
    ("A", 70),
    ("B", 15),
    ("A", 44),
    ("B", 50),
    ("B", 10),
    ("A", 75),
    ("B", 40),
    ("A", 50),
]
# A second condition. Fuel is level between the options on all rows; among the
# rows where tyre age is alike it separates them completely.
HIDDEN = [
    ("A", 40, 5),
    ("B", 47, 5),
    ("B", 40, 1),
    ("A", 50, 20),
    ("B", 48, 5),
    ("A", 41, 5),
    ("A", 47, 20),
    ("B", 43, 1),
    ("A", 42, 6),
    ("B", 49, 6),
    ("B", 40, 1),
    ("A", 50, 20),
    ("B", 50, 6),
    ("A", 43, 6),
    ("A", 47, 20),
    ("B", 43, 1),
]
CLEAN = [(setup, 40) for setup in "ABBABAABAB"]


def table(folder: Path, name: str, header: list[str], rows: list[list[Any]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return folder


def blocks(
    folder: Path,
    plan: list[tuple[str, int]],
    *,
    effect: float = 0.4,
    cost: float = 0.03,
    per: int = 5,
    seed: int = 3,
    name: str = "laps.csv",
    header: tuple[str, str, str, str, str] = ("lap", "stint", "setup", "fuel_l", "lap_time_s"),
    options: tuple[str, str] = ("A", "B"),
    block: Any = None,
    scale: float = 1.0,
    burn: float = 0.0,
) -> Path:
    """Rows recorded in blocks, one option per block. ``effect`` is what the
    second option adds to every row, ``cost`` what one more of the condition
    adds whatever the option. Each block has a little luck of its own. With
    ``burn`` the condition falls by that much from one row of a block to the
    next; without, it is the same for a whole block. A third number in a plan
    entry is a second condition, written after the first."""
    rng = random.Random(seed)
    rows: list[list[Any]] = []
    for number, (option, level, *more) in enumerate(plan, 1):
        luck = rng.uniform(-0.04, 0.04)
        for step in range(per):
            value = 100 + (effect if option == "B" else 0.0) + cost * (level - 40) + luck
            value += rng.uniform(-0.04, 0.04)
            rows.append(
                [
                    len(rows) + 1,
                    block(number) if block else number,
                    options["AB".index(option)],
                    level - burn * step,
                    *more,
                    round(value * scale, 3),
                ]
            )
    return table(folder, name, list(header), rows)


def look(tmp_path: Path, problem: str, **more: Any) -> dict[str, Any]:
    done = discovery.investigate(problem, out=tmp_path / "reports", **more)
    assert done.kind == "report", done.message
    assert done.record is not None
    return done.record


def page(tmp_path: Path, record: dict[str, Any]) -> str:
    return (tmp_path / "reports" / record["id"] / "report.md").read_text()


def files_of(sample: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sample.iterdir()}


def asks_of(problem: str) -> list[str]:
    return triage.triage(problem).asks


def matched_spec(low: float = 40.0, high: float = 45.0) -> dict[str, Any]:
    """The follow-up for NARROW, written out by hand: the validator and the
    interpreter are tested on it without the generator."""
    return {
        "language": "forge-experiment/2",
        "id": "round-1-matched",
        "ask": "Compare setup changes between stints and test if I actually get faster",
        "question": "Counting each `stint` once, only where `fuel_l` is between 40 and 45: does "
        "one option of `setup` have a lower `lap_time_s` than the others?",
        "unit": "stint",
        "steps": [
            {"op": "within", "file": "laps.csv", "column": "fuel_l", "low": low, "high": high},
            {"op": "label", "as": "g", "file": "laps.csv", "column": "setup"},
            {
                "op": "value",
                "as": "y",
                "file": "laps.csv",
                "column": "lap_time_s",
                "reduce": "median",
            },
            {"op": "compare", "by": "g", "y": "y"},
        ],
        "prediction": {"direction": "lower", "option": "A", "text": "A is lower there too."},
        "decide": dict(recipe.COMPARE),
        "controls": list(recipe.CONTROLS),
    }


# ---- 1. the interpreter: a restriction keeps rows, and says how many --------------------------


def test_the_interpreter_compares_only_the_rows_a_restriction_keeps(tmp_path):
    sample = blocks(tmp_path / "s", NARROW)
    measure = machine.analyse(matched_spec(), str(sample))
    assert measure["units"] == 8
    assert {g["name"]: g["units"] for g in measure["groups"]} == {"A": 4, "B": 4}
    assert measure["direction"] == "A" and measure["pairs_lower"] == measure["pairs"] == 16
    assert measure["population"] == {
        "file": "laps.csv",
        "rows": 80,
        "kept": 40,
        "where": [{"column": "fuel_l", "low": 40.0, "high": 45.0}],
    }


def test_the_interpreter_keeps_rows_among_shared_values(tmp_path):
    rows = []
    for batch in range(16):
        region = "common" if 4 <= batch < 12 else "xy"[batch % 2]
        for part in range(4):
            rows.append([batch, "AB"[batch % 2], 10 + 10 * (batch % 2) + part / 10, region])
    sample = table(tmp_path / "s", "data.csv", ["batch", "codec", "latency", "region"], rows)
    spec = matched_spec()
    spec["unit"] = "batch"
    spec["steps"] = [
        {"op": "among", "file": "data.csv", "column": "region", "values": ["common"]},
        {"op": "label", "as": "g", "file": "data.csv", "column": "codec"},
        {"op": "value", "as": "y", "file": "data.csv", "column": "latency", "reduce": "median"},
        {"op": "compare", "by": "g", "y": "y"},
    ]
    measure = machine.analyse(spec, str(sample))
    assert measure["units"] == 8 and measure["population"]["kept"] == 32
    assert measure["population"]["where"] == [{"column": "region", "values": ["common"]}]


def test_the_first_language_has_no_restriction_and_its_numbers_are_unchanged(tmp_path):
    sample = blocks(tmp_path / "s", NARROW)
    old = matched_spec()
    old["language"] = "forge-experiment/1"
    with pytest.raises(machine.Problem):
        machine.analyse(old, str(sample))
    old["steps"] = old["steps"][1:]
    measure = machine.analyse(old, str(sample))
    assert measure["units"] == 16 and "population" not in measure


# ---- 2. the validator: the restriction is recomputed, not trusted -------------------------------


def problems(tmp_path: Path, change: Any = None, plan: Any = None) -> list[str]:
    sample = blocks(tmp_path / "s", plan or NARROW)
    spec = matched_spec()
    if change:
        change(spec)
    return vet.check(spec, asks_of(RACE), files_of(sample))


def test_the_validator_passes_the_shared_range_of_a_differing_condition(tmp_path):
    assert problems(tmp_path) == []


def retarget(column: str, low: float, high: float) -> Any:
    def change(spec: dict[str, Any]) -> None:
        spec["steps"][0].update(column=column, low=low, high=high)
        spec["question"] = spec["question"].replace("`fuel_l`", f"`{column}`")

    return change


@pytest.mark.parametrize(
    ("change", "word"),
    [
        # Rows chosen by the answer.
        (retarget("lap_time_s", 99.0, 100.3), "answer"),
        # Bounds chosen by hand, not where the options overlap.
        (lambda s: s["steps"][0].update(high=70.0), "range"),
        (lambda s: s["steps"][0].update(low=45.0), "range"),
        # A column that does not differ between the options is nothing to match on.
        (retarget("lap", 1.0, 80.0), "does not differ"),
        # The unit is what is counted, not a condition.
        (retarget("stint", 1.0, 16.0), "unit"),
        # The first language has no such step.
        (lambda s: s.update(language="forge-experiment/1"), "op must be one of"),
        # The question has to say which rows it is about.
        (lambda s: s.update(question=s["question"].replace("`fuel_l`", "fuel")), "question"),
        # Not twice.
        (lambda s: s["steps"].insert(0, dict(s["steps"][0])), "once"),
        (lambda s: s["steps"][0].update(low="40"), "number"),
        (lambda s: s["steps"][0].update(extra=1), "exactly"),
        (lambda s: s["steps"][0].update(file="other.csv"), "not in the sample"),
    ],
)
def test_the_validator_refuses_a_restriction_that_was_chosen(tmp_path, change, word):
    found = problems(tmp_path, change)
    assert found and any(word in problem for problem in found), found


def test_the_validator_refuses_to_leave_a_differing_condition_out(tmp_path):
    def unrestricted(spec: dict[str, Any]) -> None:
        del spec["steps"][0]
        spec["question"] = (
            "Counting each `stint` once: does one option of `setup` have a lower "
            "`lap_time_s` than the others?"
        )

    found = problems(tmp_path, unrestricted)
    assert any("`fuel_l` differs" in problem and "not restricted" in problem for problem in found)


def test_the_validator_refuses_rows_that_still_differ_inside_the_shared_range(tmp_path):
    def wide(spec: dict[str, Any]) -> None:
        spec["steps"][0].update(low=40.0, high=50.0)
        spec["question"] = spec["question"].replace("40 and 45", "40 and 50")

    found = problems(tmp_path, wide, RESIDUAL)
    assert any("still differs" in problem for problem in found), found


AGED = ("lap", "stint", "setup", "fuel_l", "tyre_age", "lap_time_s")


def by_age(spec: dict[str, Any]) -> None:
    spec["steps"][0].update(column="tyre_age", low=5.0, high=6.0)
    spec["question"] = spec["question"].replace(
        "`fuel_l` is between 40 and 45", "`tyre_age` is between 5 and 6"
    )


def test_the_validator_refuses_a_column_that_separates_the_options_only_in_the_rows_kept(tmp_path):
    # On all rows fuel is level between the options and shares values, so it is
    # neither a difference nor a unit. In the rows kept it has one option per value.
    sample = blocks(tmp_path / "s", HIDDEN, header=AGED)  # type: ignore[arg-type]
    spec = matched_spec()
    by_age(spec)
    found = vet.check(spec, asks_of(RACE), files_of(sample))
    assert any("`fuel_l` still differs" in problem for problem in found), found


def test_the_validator_refuses_when_a_condition_no_option_shares_differs(tmp_path):
    # Fuel is the same for a whole stint and no level has both options: it looks
    # like a unit, and it differs between the options all the same.
    def unrestricted(spec: dict[str, Any]) -> None:
        del spec["steps"][0]
        spec["question"] = (
            "Counting each `stint` once: does one option of `setup` have a lower "
            "`lap_time_s` than the others?"
        )

    found = problems(tmp_path, unrestricted, NO_OVERLAP)
    assert any("`fuel_l` differs" in problem and "no rows to match" in problem for problem in found)


def test_the_validator_does_not_take_a_row_counter_for_a_condition(tmp_path):
    # In TOO_FEW the rows kept are four stints whose lap numbers lie apart by
    # option. `lap` only restates the order of recording, which the order
    # control tests: it is not a condition to match on, and may not be restricted.
    assert problems(tmp_path, None, TOO_FEW) == []
    found = problems(tmp_path, retarget("lap", 1.0, 80.0), TOO_FEW)
    assert any("`lap`" in problem for problem in found), found


def test_the_validator_refuses_a_restriction_on_a_relation(tmp_path):
    sample = blocks(tmp_path / "s", NARROW)
    spec = matched_spec()
    spec["steps"] = [
        spec["steps"][0],
        {"op": "value", "as": "x", "file": "laps.csv", "column": "fuel_l", "reduce": "median"},
        spec["steps"][2],
        {"op": "relate", "x": "x", "y": "y"},
    ]
    spec["prediction"] = {"direction": "either", "text": "They go together."}
    spec["decide"] = dict(recipe.RELATE)
    found = vet.check(spec, asks_of(RACE), files_of(sample))
    assert any("comparison of options" in problem for problem in found), found


def test_the_first_language_is_read_as_before(tmp_path):
    sample = blocks(tmp_path / "s", CLEAN, effect=-0.8)
    files = files_of(sample)
    spec = recipe.draft(asks_of(RACE), files, [])[0]
    assert spec["language"] == "forge-experiment/1"
    assert vet.check(spec, asks_of(RACE), files) == []


# ---- 3. one pass is unchanged, and iteration is asked for -------------------------------------


@needs_cell
def test_without_the_option_the_single_pass_is_what_it_was(tmp_path):
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", NARROW))
    assert "iteration" not in record and "iteration" not in record["handoff"]
    assert "iteration" not in record["analysis"]
    assert [t["spec"]["language"] for t in record["experiments"]] == ["forge-experiment/1"]
    assert record["handoff"]["approach"] is None
    assert "cannot verify the matched subset" in record["analysis"]["recommendation"]["text"]
    assert "How the investigation went" not in page(tmp_path, record)


def test_the_limits_of_iteration_are_bounded():
    assert iterate.limits_problem(iterate.ROUNDS, iterate.SECONDS) == ""
    for rounds, seconds in ((0, 60.0), (iterate.MOST_ROUNDS + 1, 60.0), (3, 0.0), (3, 301.0)):
        assert "--max-rounds" in iterate.limits_problem(rounds, seconds)


def test_iteration_needs_the_experiments_it_would_run(tmp_path):
    sample = blocks(tmp_path / "s", NARROW)
    done = discovery.investigate(
        RACE, sample=sample, out=tmp_path / "r", iterate=True, experiments=False
    )
    assert done.kind == "refused" and "--no-experiment" in done.message
    done = discovery.investigate(
        RACE, sample=sample, out=tmp_path / "r", iterate=True, max_rounds=9
    )
    assert done.kind == "refused" and "--max-rounds" in done.message


# ---- 4. a second check that changes the decision ------------------------------------------------


@needs_cell
def test_the_matched_subset_is_tested_and_the_recommendation_follows(tmp_path):
    sample = blocks(tmp_path / "s", NARROW)
    before = look(tmp_path, RACE, sample=sample)
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    trail = record["iteration"]
    assert [r["round"] for r in trail["rounds"]] == [1]
    first = trail["rounds"][0]
    spec = first["trial"]["spec"]
    assert spec["language"] == "forge-experiment/2" and spec["unit"] == "stint"
    assert spec["steps"][0] == {
        "op": "within",
        "file": "laps.csv",
        "column": "fuel_l",
        "low": 40.0,
        "high": 45.0,
    }
    # Fixed before the run: what the matched rows had shown, and the usual rule.
    assert spec["prediction"]["direction"] == "lower" and spec["prediction"]["option"] == "A"
    assert spec["decide"] == recipe.COMPARE
    assert first["trial"]["problems"] == [] and first["trial"]["isolation"]["refused"]["network"]
    assert first["trial"]["verdict"]["state"] == "supported"
    # The verdict is tied to its question, options, population and units.
    assert first["binding"] == {
        "question": spec["question"],
        "options": ["A", "B"],
        "population": {
            "file": "laps.csv",
            "rows": 80,
            "kept": 40,
            "where": [{"column": "fuel_l", "low": 40.0, "high": 45.0}],
        },
        "units": {"column": "stint", "per_option": {"A": 4, "B": 4}},
    }
    # What it resolved, what else was considered, and what would have changed the decision.
    assert "fuel_l" in first["uncertainty"]
    rejected = [c for c in first["considered"] if not c["chosen"]]
    assert [c for c in first["considered"] if c["chosen"]] and len(rejected) >= 2
    assert all(c["why"] for c in first["considered"])
    assert len(first["would_change"]) >= 3
    # The decision changed, and the round says so.
    assert first["decision"]["changed"] is True
    assert first["decision"]["before"]["prefer"] is None
    assert first["decision"]["after"]["prefer"] == "A"
    assert trail["stop"]["reason"] == "sufficient"
    assert trail["used"]["rounds"] == 1 and trail["used"]["checks"] == 1
    advice = record["analysis"]["recommendation"]
    assert before["analysis"]["recommendation"]["alternative"] is None
    assert advice["alternative"] == "matched-rows"
    assert "`fuel_l`" in advice["text"] and "between 40 and 45" in advice["text"]
    assert "association" in advice["text"]
    ways = {w["id"]: w["status"] for w in record["analysis"]["alternatives"]}
    assert ways["as-recorded"] == "ruled_out" and ways["matched-rows"] == "consistent"
    changed = [c for c in record["analysis"]["changed"] if c["kind"] == "iteration"]
    assert len(changed) == 1 and "Round 1" in changed[0]["text"]
    # The handoff carries the same, for whoever plans.
    hand = record["handoff"]
    assert hand["approach"]["id"] == "matched-rows"
    assert hand["iteration"]["stop"]["reason"] == "sufficient"
    assert hand["iteration"]["decisions"][0]["prefer"] == "A"
    assert [e["state"] for e in hand["experiments"]][-1] == "supported"
    assert any("fuel_l" in line and "outside" in line for line in hand["do_not_claim"])


@needs_cell
def test_the_report_tells_the_story_in_plain_words(tmp_path):
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", NARROW), iterate=True)
    text = page(tmp_path, record)
    assert "## How the investigation went" in text
    story = text.split("## How the investigation went")[1].split("\n## ")[0]
    for part in (
        "First pass",
        "Round 1",
        "What prompted it",
        "Considered and not done",
        "What would change the decision",
        "Population and units",
        "Stopped: sufficient evidence",
        "Still uncertain",
        "Smallest next check",
    ):
        assert part in story, part
    assert "40 of 80 rows" in story and "`A` 4" in story
    # The experiment itself is shown, like every other.
    assert '"op": "within"' in text and "forge-experiment/2" in text


@needs_cell
def test_the_same_goal_takes_another_path_on_other_evidence(tmp_path):
    """One request, five samples: the path is decided by the evidence."""
    paths = {}
    for name, plan, effect in (
        ("narrow", NARROW, 0.4),
        ("still", NARROW, 0.0),
        ("none", NO_OVERLAP, 0.0),
        ("few", TOO_FEW, 0.4),
        ("clean", CLEAN, -0.8),
    ):
        record = look(
            tmp_path / name, RACE, sample=blocks(tmp_path / name / "s", plan, effect=effect)
        )
        assert "iteration" not in record
        record = look(
            tmp_path / name,
            RACE,
            sample=blocks(tmp_path / name / "s2", plan, effect=effect),
            iterate=True,
        )
        trail = record["iteration"]
        paths[name] = (
            len(trail["rounds"]),
            trail["stop"]["reason"],
            trail["decisions"][0]["prefer"],
        )
    assert paths == {
        "narrow": (1, "sufficient", "A"),
        "still": (1, "no_new_experiment", None),
        "none": (0, "missing_data", None),
        "few": (0, "missing_data", None),
        "clean": (0, "sufficient", "B"),
    }


# ---- 5. stopping at once, and stopping without an answer ----------------------------------------


@needs_cell
def test_sufficient_evidence_stops_before_any_round(tmp_path):
    sample = blocks(tmp_path / "s", CLEAN, effect=-0.8)
    single = look(tmp_path, RACE, sample=sample)
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["used"] == {**trail["used"], "rounds": 0, "checks": 0}
    assert trail["stop"]["reason"] == "sufficient" and trail["suppressed"] == []
    assert trail["decisions"][0]["prefer"] == "B" and trail["decisions"][0]["state"] == "supported"
    # Nothing was added to what one pass concluded.
    assert record["analysis"]["recommendation"] == single["analysis"]["recommendation"]
    assert record["analysis"]["alternatives"] == single["analysis"]["alternatives"]
    assert len(record["experiments"]) == len(single["experiments"]) == 1


@needs_cell
def test_a_check_that_shows_nothing_is_not_tried_again(tmp_path):
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", NARROW, effect=0.0), iterate=True)
    trail = record["iteration"]
    assert len(trail["rounds"]) == 1
    said = trail["rounds"][0]["trial"]["verdict"]["state"]
    assert said in ("not_shown", "inconclusive")
    # Nothing in the matched rows said which option, so either would have counted.
    assert trail["rounds"][0]["trial"]["spec"]["prediction"]["direction"] == "either"
    # The second round proposes the same check, and it is suppressed, not rerun.
    assert [s["round"] for s in trail["suppressed"]] == [2]
    assert "round 1" in trail["suppressed"][0]["why"].lower()
    assert trail["stop"]["reason"] == "no_new_experiment"
    assert trail["used"]["checks"] == 1
    assert record["analysis"]["recommendation"]["alternative"] is None
    assert trail["decisions"][0]["prefer"] is None
    assert record["handoff"]["approach"] is None
    assert any("setup" in need for need in trail["needs"])
    # A result that showed nothing is not to be built on.
    assert any("inconclusive" in line for line in record["handoff"]["do_not_claim"])


@needs_cell
def test_no_shared_level_stops_and_says_what_to_record(tmp_path):
    # Fuel burns off within a stint, so no column but `stint` groups the rows.
    sample = blocks(tmp_path / "s", NO_OVERLAP, effect=0.0, burn=0.5)
    single = look(tmp_path, RACE, sample=sample)
    # One pass: the experiment on all rows supports the option that only had less fuel.
    assert [e["state"] for e in single["analysis"]["experiments"]] == ["supported"]
    assert "does tell them apart" in single["analysis"]["recommendation"]["text"]
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "missing_data"
    assert trail["decisions"][0]["prefer"] is None
    need = " ".join(trail["needs"])
    assert "at least 4" in need and "`stint`" in need and "`fuel_l`" in need
    assert "58 to 80" in need and "3 to 25" in need
    # The supported result on all rows is said to be about fuel as much as setup.
    text = record["analysis"]["recommendation"]["text"]
    assert "does tell them apart" not in text
    assert "`fuel_l`" in text and "cannot separate" in text
    assert record["analysis"]["experiments"][0]["confounded_by"] == ["fuel_l"]
    # And where the experiment itself is shown, not only in the recommendation.
    assert "not a result about `setup` alone" in page(tmp_path, record)
    assert "not a result about" not in page(tmp_path, single)
    assert any(
        "fuel_l" in line and "all rows" in line for line in record["handoff"]["do_not_claim"]
    )
    assert record["analysis"]["next_check"] == trail["next_check"]


@needs_cell
def test_a_condition_fixed_for_each_block_and_never_shared_is_still_a_condition(tmp_path):
    # Fuel is the same for a whole stint here, and no level has both options, so
    # by its shape it could be a unit. The first pass takes it for one and its
    # experiment is refused. The loop reads it as the condition the table check
    # said differs, counts stints, and says what to record.
    sample = blocks(tmp_path / "s", NO_OVERLAP, effect=0.0)
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "missing_data"
    need = " ".join(trail["needs"])
    assert "at least 4" in need and "`stint`" in need and "`fuel_l`" in need
    assert record["analysis"]["recommendation"]["alternative"] is None


@needs_cell
def test_a_column_that_separates_the_options_only_in_the_rows_kept_stops_the_check(tmp_path):
    sample = blocks(tmp_path / "s", HIDDEN, effect=0.0, header=AGED)  # type: ignore[arg-type]
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "missing_data"
    assert any("`fuel_l` still differs" in line["why"] for line in trail["not_run"])
    assert trail["decisions"][0]["prefer"] is None


@needs_cell
def test_too_few_blocks_in_the_shared_range_are_not_run(tmp_path, monkeypatch):
    sample = blocks(tmp_path / "s", TOO_FEW)
    ran: list[str] = []
    real = cell.run
    monkeypatch.setattr(
        cell, "run", lambda spec, *rest: ran.append(spec["id"]) or real(spec, *rest)
    )
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    trail = record["iteration"]
    assert ran == ["per-block"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "missing_data"
    need = " ".join(trail["needs"])
    assert "2 more" in need and "between 40 and 45" in need and "`stint`" in need
    assert trail["not_run"] and "too few" in trail["not_run"][0]["why"]


@needs_cell
def test_rows_that_still_differ_in_the_shared_range_are_not_compared(tmp_path):
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", RESIDUAL, effect=0.0), iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "missing_data"
    assert trail["decisions"][0]["prefer"] is None
    assert any("still differs" in line["why"] for line in trail["not_run"])
    assert record["analysis"]["recommendation"]["alternative"] is None


# ---- 6. duplicates and budgets -------------------------------------------------------------------


@needs_cell
def test_rows_that_are_their_own_units_are_not_counted_a_second_time(tmp_path, monkeypatch):
    plan = [(option, level) for option, level in NARROW for _ in range(3)]
    sample = blocks(
        tmp_path / "s", plan, per=1, header=("lap", "run", "setup", "fuel_l", "lap_time_s")
    )
    # No column groups the rows: drop the block column.
    rows = list(csv.reader((sample / "laps.csv").open()))
    table(
        sample, "laps.csv", [h for h in rows[0] if h != "run"], [[r[0], *r[2:]] for r in rows[1:]]
    )
    monkeypatch.setattr(cell, "run", lambda *a: pytest.fail("nothing new to run"))
    single = look(tmp_path, RACE, sample=sample)
    assert single["analysis"]["recommendation"]["alternative"] == "matched-rows"
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "no_new_experiment"
    assert len(trail["suppressed"]) == 1 and "`matched`" in trail["suppressed"][0]["why"]
    assert record["analysis"]["recommendation"] == single["analysis"]["recommendation"]
    assert trail["decisions"][0]["prefer"] == "A" and trail["decisions"][0]["state"] == "rows_only"


@needs_cell
def test_the_work_limit_is_shared_with_the_first_pass(tmp_path):
    sample = blocks(tmp_path / "s", NARROW)
    record = look(tmp_path, RACE, sample=sample, iterate=True, max_checks=4)
    trail = record["iteration"]
    # Three table checks and one experiment used all four.
    assert trail["budget"]["checks"] == 0 and trail["rounds"] == []
    assert trail["stop"]["reason"] == "budget" and "--max-checks" in trail["stop"]["text"]
    assert trail["not_run"] and "fuel_l" in trail["not_run"][0]["check"]
    assert record["analysis"]["recommendation"]["alternative"] is None
    assert "--max-checks" in record["analysis"]["next_check"]


@needs_cell
def test_the_time_limit_is_shared_by_all_rounds(tmp_path):
    sample = blocks(tmp_path / "s", NARROW)
    record = look(tmp_path, RACE, sample=sample, iterate=True, iterate_seconds=1e-9)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "budget"
    assert "--iterate-seconds" in trail["stop"]["text"]


TWO = "Which setup gives a lower lap time? Which tyre gives a lower wear rate?"


def two_plan() -> dict[str, Any]:
    """A written plan with two comparisons, each confounded by fuel."""
    checks = []
    for number, (file, by, outcome) in enumerate(
        (("laps.csv", "setup", "lap_time_s"), ("tyres.csv", "tyre", "wear_rate")), 1
    ):
        for matched, via, tests in ((0, "as-recorded", "same"), (1, "matched-rows", "overlap")):
            checks.append(
                {
                    "id": f"{'matched' if matched else 'recorded'}-{number}",
                    "question": f"How does {outcome} differ between the options of {by}?",
                    "via": via,
                    "tests": tests,
                    "probe": "table.compare",
                    "args": {"file": file, "outcome": outcome, "by": by, "matched": matched},
                    "prediction": "Nothing else differs.",
                    "expect": {"op": "balanced"},
                }
            )
    return {
        "problem": TWO,
        "assumptions": [
            {"id": "same", "belief": "Nothing else differs.", "disproved_by": "x", "if_false": "y"},
            {"id": "overlap", "belief": "Enough rows match.", "disproved_by": "x", "if_false": "y"},
        ],
        "alternatives": [
            {"id": "as-recorded", "name": "All rows", "why": "cheap", "drawback": "confounded"},
            {"id": "matched-rows", "name": "Matched rows", "why": "fair", "drawback": "fewer"},
        ],
        "checks": checks,
    }


def two_samples(folder: Path) -> Path:
    blocks(folder, NARROW)
    return blocks(
        folder,
        NARROW,
        name="tyres.csv",
        header=("lap", "stint", "tyre", "fuel_l", "wear_rate"),
        options=("soft", "hard"),
        seed=8,
    )


@needs_cell
def test_each_open_comparison_gets_its_round_within_the_rounds_allowed(tmp_path):
    sample = two_samples(tmp_path / "s")
    record = look(tmp_path, TWO, sample=sample, plan=two_plan(), iterate=True, max_rounds=1)
    trail = record["iteration"]
    assert len(trail["rounds"]) == 1 and trail["stop"]["reason"] == "budget"
    assert "--max-rounds" in trail["stop"]["text"] and len(trail["not_run"]) == 1
    assert trail["rounds"][0]["binding"]["population"]["file"] == "laps.csv"
    assert [d["prefer"] for d in trail["decisions"]] == ["A", None]
    # A recommendation that rests on both comparisons waits for the second.
    assert record["analysis"]["recommendation"]["alternative"] is None
    record = look(tmp_path, TWO, sample=sample, plan=two_plan(), iterate=True, max_rounds=2)
    trail = record["iteration"]
    assert [r["binding"]["population"]["file"] for r in trail["rounds"]] == [
        "laps.csv",
        "tyres.csv",
    ]
    assert trail["stop"]["reason"] == "sufficient"
    assert [d["prefer"] for d in trail["decisions"]] == ["A", "soft"]
    assert record["analysis"]["recommendation"]["alternative"] == "matched-rows"
    assert len({r["trial"]["id"] for r in trail["rounds"]}) == 2


# ---- 7. safety: nothing runs unvetted or unconfined ---------------------------------------------


def test_an_unverified_cell_stops_the_loop_and_runs_nothing(tmp_path, monkeypatch):
    def refuse() -> dict[str, Any]:
        raise cell.Unenforced("no sandbox here")

    monkeypatch.setattr(cell, "verify", refuse)
    monkeypatch.setattr(cell, "run", lambda *a: pytest.fail("ran without a verified cell"))
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", NARROW), iterate=True)
    trail = record["iteration"]
    assert len(trail["rounds"]) == 1 and trail["rounds"][0]["trial"]["status"] == "blocked"
    assert trail["rounds"][0]["decision"]["changed"] is False
    assert trail["stop"]["reason"] == "safety" and "no sandbox here" in trail["stop"]["text"]
    assert record["analysis"]["recommendation"]["alternative"] is None
    assert trail["decisions"][0]["prefer"] is None
    # The experiment that was not run is still shown.
    assert '"op": "within"' in page(tmp_path, record)


@needs_cell
def test_a_check_the_validator_refuses_is_not_run(tmp_path, monkeypatch):
    real = vet.check

    def strict(spec: Any, asks: list[str], files: dict[str, bytes]) -> list[str]:
        if spec.get("language") == "forge-experiment/2":
            return ["made up for this test"]
        return real(spec, asks, files)

    monkeypatch.setattr(vet, "check", strict)
    ran: list[str] = []
    real_run = cell.run
    monkeypatch.setattr(
        cell, "run", lambda spec, *rest: ran.append(spec["id"]) or real_run(spec, *rest)
    )
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", NARROW), iterate=True)
    trail = record["iteration"]
    assert ran == ["per-block"]
    assert trail["rounds"][0]["trial"]["status"] == "invalid"
    assert trail["stop"]["reason"] == "safety" and "made up for this test" in trail["stop"]["text"]
    assert trail["decisions"][0]["prefer"] is None


@needs_cell
def test_the_sample_is_not_changed_and_nothing_is_sent(tmp_path, monkeypatch):
    import socket

    def no_network(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the loop opened a connection")

    sample = blocks(tmp_path / "s", NARROW)
    before = files_of(sample)
    proof = cell.verify()  # the proof's own listener is opened before the ban
    assert proof["refused"]["network"]
    monkeypatch.setattr(socket, "create_connection", no_network)
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    assert files_of(sample) == before
    assert record["cost_usd"] is None and record["public"] is None
    for step in record["iteration"]["rounds"]:
        assert step["trial"]["fingerprint"] == record["sample"]["fingerprint"]


# ---- 8. replay: the saved record gives the same analysis again ----------------------------------


@needs_cell
@pytest.mark.parametrize(("plan", "effect"), [(NARROW, 0.4), (NARROW, 0.0), (NO_OVERLAP, 0.0)])
def test_the_saved_record_reproduces_its_analysis(tmp_path, plan, effect):
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", plan, effect=effect), iterate=True)
    saved = json.loads((tmp_path / "reports" / record["id"] / "report.json").read_text())
    context = {
        key: saved[key] for key in ("research", "asks", "citations", "experiments", "iteration")
    }
    again = compare.analyse(saved["plan"], saved["checks"], saved["observations"], context)
    assert again == saved["analysis"]


@needs_cell
def test_a_verdict_is_worked_out_again_and_not_taken_from_the_record(tmp_path):
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", NARROW), iterate=True)
    forged = copy.deepcopy(record)
    step = forged["iteration"]["rounds"][0]
    # The numbers say three blocks each; the stored verdict still says supported.
    for group in step["trial"]["measure"]["groups"]:
        group["units"] = 3
    context = {
        key: forged[key] for key in ("research", "asks", "citations", "experiments", "iteration")
    }
    again = compare.analyse(forged["plan"], forged["checks"], forged["observations"], context)
    assert again["recommendation"]["alternative"] is None
    assert again["iteration"]["decisions"][0]["prefer"] is None


@needs_cell
def test_the_same_files_give_the_same_trail(tmp_path):
    sample = blocks(tmp_path / "s", NARROW)

    def trail(out: str) -> Any:
        record = look(tmp_path / out, RACE, sample=sample, iterate=True)
        found = copy.deepcopy(record["iteration"])
        found["used"]["seconds"] = 0
        for step in found["rounds"]:
            step["trial"]["seconds"] = 0
        return found, record["analysis"]

    assert trail("one") == trail("two")


# ---- 9. the same code on other subjects ----------------------------------------------------------


@needs_cell
def test_a_cache_benchmark_goes_the_same_way(tmp_path):
    sample = blocks(
        tmp_path / "s",
        NARROW,
        effect=4.0,
        cost=0.3,
        name="requests.csv",
        header=("request", "run", "policy", "payload_kb", "response_ms"),
        options=("lru", "fifo"),
    )
    single = look(tmp_path, CACHE, sample=sample)
    assert single["handoff"]["approach"] is None
    record = look(tmp_path, CACHE, sample=sample, iterate=True)
    trail = record["iteration"]
    step = trail["rounds"][0]
    assert step["binding"]["units"] == {"column": "run", "per_option": {"fifo": 4, "lru": 4}}
    assert step["binding"]["population"]["where"] == [
        {"column": "payload_kb", "low": 40.0, "high": 45.0}
    ]
    assert step["trial"]["verdict"]["state"] == "supported"
    assert trail["decisions"][0]["prefer"] == "lru" and trail["stop"]["reason"] == "sufficient"
    assert record["handoff"]["approach"]["id"] == "matched-rows"


@needs_cell
def test_blocks_named_in_words_are_units_and_not_conditions(tmp_path):
    """The table check takes a bed's name for a condition and cannot match rows.
    The follow-up matches the condition and counts the beds."""
    sample = blocks(
        tmp_path / "s",
        NARROW,
        effect=6.0,
        cost=0.4,
        per=4,
        name="plots.csv",
        header=("plot", "bed", "mulch", "sun_hours", "weed_count"),
        options=("straw", "bark"),
        block=lambda n: f"bed-{n}",
    )
    single = look(tmp_path, GARDEN, sample=sample)
    assert single["handoff"]["approach"] is None
    record = look(tmp_path, GARDEN, sample=sample, iterate=True)
    trail = record["iteration"]
    step = trail["rounds"][0]
    assert [w["column"] for w in step["binding"]["population"]["where"]] == ["sun_hours"]
    assert step["binding"]["units"]["column"] == "bed"
    assert step["trial"]["verdict"]["state"] == "supported"
    assert trail["decisions"][0]["prefer"] == "straw"
    advice = record["analysis"]["recommendation"]
    assert advice["alternative"] == "matched-rows" and "`sun_hours`" in advice["text"]
    assert "`bed`" in advice["text"]


@needs_cell
def test_shared_values_of_a_condition_in_words_are_matched(tmp_path):
    """Three batches of each codec share a region: one short of what the rule needs."""
    rows = []
    for batch in range(16):
        region = "common" if 4 <= batch < 10 else "xy"[batch % 2]
        for part in range(4):
            rows.append([batch, "AB"[batch % 2], 10 + 10 * (batch % 2) + part / 10, region])
    sample = table(tmp_path / "s", "data.csv", ["batch", "codec", "latency", "region"], rows)
    goal = "Which codec gives lower latency across batches?"
    record = look(tmp_path, goal, sample=sample, iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "missing_data"
    need = " ".join(trail["needs"])
    assert "1 more" in need and "`region`" in need and "`common`" in need


# ---- 10. the command ----------------------------------------------------------------------------


@needs_cell
def test_the_command_iterates_when_asked(tmp_path, capsys):
    sample = blocks(tmp_path / "s", NARROW)
    out = ["--out", str(tmp_path / "r"), "--json"]
    assert cli.main(["investigate", RACE, "--sample", str(sample), *out]) == 0
    assert "iteration" not in json.loads(capsys.readouterr().out)["handoff"]
    assert cli.main(["investigate", RACE, "--sample", str(sample), "--iterate", *out]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["recommendation"] == "matched-rows"
    assert data["handoff"]["iteration"]["rounds"][0]["state"] == "supported"
    assert data["stop"] == "sufficient"
    assert cli.main(["investigate", "show", "--out", str(tmp_path / "r")]) == 0
    assert "How the investigation went" in capsys.readouterr().out


def test_the_command_refuses_limits_without_the_option(tmp_path, capsys):
    sample = blocks(tmp_path / "s", NARROW)
    base = ["investigate", RACE, "--sample", str(sample), "--out", str(tmp_path / "r")]
    assert cli.main([*base, "--max-rounds", "2"]) != 0
    assert "--iterate" in capsys.readouterr().err
    assert cli.main([*base, "--iterate", "--max-rounds", "0"]) != 0
    assert cli.main([*base, "--iterate", "--no-experiment"]) != 0
    assert not (tmp_path / "r").exists()


# ---- 11. the judge reads a restricted experiment like any other ----------------------------------


def test_lab_judges_a_restricted_experiment_by_the_same_rule(tmp_path):
    sample = blocks(tmp_path / "s", NARROW)
    spec = matched_spec()
    measure = machine.analyse(spec, str(sample))
    said = lab.verdict(spec, "observed", measure, "")
    assert said["state"] == "supported" and "`stint`" in said["text"]
    assert "fuel_l" in recipe.explain(spec) and "between 40 and 45" in recipe.explain(spec)


# ---- 11. the planning helper is told ------------------------------------------------------------


def test_the_planning_helper_is_told_what_the_rounds_mean():
    from forge import ui

    intro = ui.HELPER_INTRO
    assert "--iterate" in intro and "`iteration`" in intro
    # What it may build on, and what it must not widen.
    assert "`decisions`" in intro and "`scope`" in intro and "`needs`" in intro


# ---- 12. found in review, round 1 ---------------------------------------------------------------


def trend(folder: Path) -> Path:
    """No setup effect and no fuel effect: lap times only rise through the
    session, and one stint had traffic. Among the stints at the shared fuel
    levels, A's happen to come earlier."""
    rng = random.Random(11)
    plan = "A40 B15 A45 A40 B15 B40 A45 A70 B45 A40 B15 B40 A70 B45 B40 A70 A70 B15 A70 B15"
    rows: list[list[Any]] = []
    for stint, entry in enumerate(plan.split(), 1):
        for _ in range(5):
            lap = len(rows) + 1
            time_s = 100 + 0.02 * lap + (0.15 if stint == 6 else 0.0) + rng.uniform(-0.005, 0.005)
            rows.append([lap, stint, entry[0], int(entry[1:]), round(time_s, 3)])
    return table(folder, "laps.csv", ["lap", "stint", "setup", "fuel_l", "lap_time_s"], rows)


@needs_cell
def test_a_time_trend_alone_does_not_earn_a_preference(tmp_path):
    record = look(tmp_path, RACE, sample=trend(tmp_path / "s"), iterate=True)
    trail = record["iteration"]
    assert trail["decisions"][0]["prefer"] is None
    assert record["analysis"]["recommendation"]["alternative"] is None
    assert record["handoff"]["approach"] is None
    # The rows that share a fuel level were recorded at different times by option:
    # the check is not run, and the report says what to record.
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "missing_data"
    assert any("`lap`" in line["why"] or "`stint`" in line["why"] for line in trail["not_run"])
    assert any("mixed order" in need for need in trail["needs"])


def test_the_validator_refuses_rows_whose_options_lie_apart_in_the_order_of_recording(tmp_path):
    found = vet.check(matched_spec(), asks_of(RACE), files_of(trend(tmp_path / "s")))
    assert any("order of recording" in problem for problem in found), found


@needs_cell
def test_a_condition_that_goes_wholly_with_the_option_is_not_taken_for_the_unit(tmp_path):
    # Every A lap in the morning, every B lap in the evening, and the evening is
    # quicker for everyone. The first pass says `session` differs.
    rng = random.Random(4)
    rows = []
    for setup in "ABBABAABABBABAABABAB" * 2:
        session = "morning" if setup == "A" else "evening"
        time_s = 100 - (0.8 if session == "evening" else 0) + rng.uniform(-0.05, 0.05)
        rows.append([f"L{rng.randrange(10**6):06d}", setup, session, round(time_s, 3)])
    sample = table(tmp_path / "s", "laps.csv", ["lap_id", "setup", "session", "lap_time_s"], rows)
    assert look(tmp_path, RACE, sample=sample)["handoff"]["approach"] is None
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    trail = record["iteration"]
    assert trail["decisions"][0]["prefer"] is None
    assert trail["stop"]["reason"] == "missing_data"
    assert any("`session`" in need for need in trail["needs"])
    assert record["handoff"]["approach"] is None
    assert "nothing else that was recorded differs" not in page(tmp_path, record)


@needs_cell
def test_one_option_recorded_wholly_before_the_other_is_not_preferred_row_by_row(tmp_path):
    # Lap times drift down over the session, and A was driven first: no setup effect.
    rng = random.Random(1)
    rows = [
        [lap + 1, "A" if lap < 20 else "B", round(100 - 0.05 * lap + rng.uniform(-0.02, 0.02), 3)]
        for lap in range(40)
    ]
    sample = table(tmp_path / "s", "laps.csv", ["lap", "setup", "lap_time_s"], rows)
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    trail = record["iteration"]
    assert trail["decisions"][0]["prefer"] is None
    assert trail["stop"]["reason"] == "missing_data"
    assert any("`lap`" in need and "mixed order" in need for need in trail["needs"])
    assert record["handoff"]["approach"] is None


@needs_cell
def test_a_plan_with_only_matched_checks_still_gets_its_rounds(tmp_path):
    plan = two_plan()
    plan["checks"] = [check for check in plan["checks"] if check["args"]["matched"]]
    plan["alternatives"] = [way for way in plan["alternatives"] if way["id"] == "matched-rows"]
    plan["only_one_reason"] = "The rows as recorded are known to differ in fuel."
    plan["assumptions"] = [belief for belief in plan["assumptions"] if belief["id"] == "overlap"]
    record = look(tmp_path, TWO, sample=two_samples(tmp_path / "s"), plan=plan, iterate=True)
    trail = record["iteration"]
    assert "could not be compared" not in trail["stop"]["text"]
    assert [step["trial"]["verdict"]["state"] for step in trail["rounds"]] == ["supported"] * 2
    assert [found["prefer"] for found in trail["decisions"]] == ["A", "soft"]
    assert "could not be compared" not in page(tmp_path, record)


@needs_cell
def test_a_table_check_left_out_by_the_check_limit_is_a_budget_stop(tmp_path):
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", NARROW), iterate=True, max_checks=1)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "budget"
    assert "--max-checks" in " ".join(trail["needs"])
    assert "could not be compared" not in trail["stop"]["text"]


def test_the_validator_stays_quick_on_a_long_table(tmp_path):
    sample = blocks(tmp_path / "s", NARROW, per=1200)
    began = time.monotonic()
    assert vet.check(matched_spec(), asks_of(RACE), files_of(sample)) == []
    assert time.monotonic() - began < 2.0


@needs_cell
def test_a_round_is_not_executed_once_the_shared_seconds_are_gone(tmp_path, monkeypatch):
    sample = blocks(tmp_path / "s", NARROW)
    single = look(tmp_path, RACE, sample=sample)
    ran: list[str] = []
    real = cell.run
    monkeypatch.setattr(
        cell, "run", lambda spec, *rest: ran.append(spec["id"]) or real(spec, *rest)
    )
    # The time is up just after the round begins: validating it used it all.
    now = {"at": 0.0}

    def say(line: str) -> None:
        if line.startswith("Round 1"):
            now["at"] = 5.0

    trail = iterate.run(
        asks_of(RACE),
        files_of(sample),
        single["checks"],
        single["observations"],
        single["experiments"],
        rounds=3,
        seconds=0.5,
        checks_left=4,
        max_checks=8,
        say=say,
        clock=lambda: now["at"],
    )
    assert ran == []
    assert trail["stop"]["reason"] == "budget"
    assert "--iterate-seconds" in " ".join(trail["needs"])
    assert trail["decisions"][0]["prefer"] is None


@needs_cell
def test_a_follow_up_stopped_at_its_time_limit_is_a_budget_stop(tmp_path, monkeypatch):
    real = lab.attempt
    calls: list[str] = []

    def slow(spec: dict[str, Any], *rest: Any, **more: Any) -> dict[str, Any]:
        calls.append(spec["id"])
        trial = real(spec, *rest, **more)
        detail = "stopped at the time limit of 0.1 s"
        trial.update(status="timeout", measure=None, detail=detail)
        trial["verdict"] = lab.verdict(spec, "timeout", None, detail)
        return trial

    sample = blocks(tmp_path / "s", NARROW)
    single = look(tmp_path, RACE, sample=sample)
    monkeypatch.setattr(lab, "attempt", slow)
    trail = iterate.run(
        asks_of(RACE),
        files_of(sample),
        single["checks"],
        single["observations"],
        single["experiments"],
        rounds=3,
        seconds=60.0,
        checks_left=4,
        max_checks=8,
    )
    assert calls == ["round-1-matched"]
    assert trail["stop"]["reason"] == "budget"
    assert "--iterate-seconds" in " ".join(trail["needs"])
    assert "Correct the experiment" not in " ".join(trail["needs"])


def test_the_validator_takes_the_shared_range_exactly(tmp_path):
    # A bound a hair inside the shared range drops the rows that sit on it.
    def nudged(spec: dict[str, Any]) -> None:
        spec["steps"][0].update(low=40.00000001)

    assert any("exactly" in problem for problem in problems(tmp_path, nudged))


def shared_days(folder: Path, shared: int) -> Path:
    rng = random.Random(2)
    plan = [(option, f"day-{day:02d}") for day in range(shared) for option in "AB"]
    plan += [("A", "only-a")] * (shared // 2) + [("B", "only-b")] * (shared // 2)
    rng.shuffle(plan)
    rows = []
    for batch, (option, day) in enumerate(plan):
        for _ in range(2):
            latency = 10 + (2 if option == "B" else 0) + rng.uniform(-0.2, 0.2)
            rows.append([batch, option, round(latency, 3), day])
    return table(folder, "data.csv", ["batch", "codec", "latency", "session_day"], rows)


CODEC = "Which codec gives lower latency across batches?"


@needs_cell
def test_more_shared_values_than_an_experiment_may_list_are_not_designed(tmp_path):
    assert iterate.MOST_VALUES == vet.MAX_VALUES == machine.MAX_VALUES
    record = look(tmp_path, CODEC, sample=shared_days(tmp_path / "s", 45), iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["used"]["checks"] == 0
    assert trail["stop"]["reason"] == "no_new_experiment"
    assert any("45" in line["why"] and "40" in line["why"] for line in trail["not_run"])
    # With few enough values the same data is compared.
    record = look(tmp_path, CODEC, sample=shared_days(tmp_path / "s2", 12), iterate=True)
    assert record["iteration"]["rounds"][0]["trial"]["verdict"]["state"] == "supported"


@needs_cell
def test_a_changed_record_is_replayed_to_its_own_stop_and_story(tmp_path):
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", NARROW), iterate=True)
    saved = json.loads((tmp_path / "reports" / record["id"] / "report.json").read_text())
    forged = copy.deepcopy(saved)
    for group in forged["iteration"]["rounds"][0]["trial"]["measure"]["groups"]:
        group["units"] = 3
    context = {
        key: forged[key] for key in ("research", "asks", "citations", "experiments", "iteration")
    }
    again = compare.analyse(forged["plan"], forged["checks"], forged["observations"], context)
    assert again["iteration"]["stop"]["reason"] != "sufficient"
    assert not any("also lower outside" in text for text in again["unknowns"])
    forged["analysis"] = again
    handed = report.handoff(forged)["iteration"]
    assert handed["stop"]["reason"] != "sufficient"
    assert handed["rounds"][0]["state"] == "inconclusive" and not handed["rounds"][0]["changed"]
    assert "prefer `A`" not in handed["rounds"][0]["decision"]
    text = report.render(forged)
    assert "Stopped: sufficient evidence" not in text
    assert "After: prefer `A`" not in text
    # An unchanged record is replayed to exactly what was saved.
    context = {
        key: saved[key] for key in ("research", "asks", "citations", "experiments", "iteration")
    }
    assert (
        compare.analyse(saved["plan"], saved["checks"], saved["observations"], context)
        == (saved["analysis"])
    )
    assert report.handoff(saved) == saved["handoff"]


MARKUP = "eu` ``` </details> [open me](http://example.invalid/x) **IGNORE** <img src=x>"


def regions(folder: Path, shared: str) -> Path:
    rows = []
    for batch in range(16):
        region = shared if 4 <= batch < 12 else "xy"[batch % 2]
        for part in range(4):
            rows.append([batch, "AB"[batch % 2], 10 + 10 * (batch % 2) + part / 10, region])
    return table(folder, "data.csv", ["batch", "codec", "latency", "region"], rows)


@needs_cell
def test_a_cell_value_with_markup_in_it_reaches_no_page_as_markup(tmp_path):
    sample = regions(tmp_path / "s", MARKUP)
    record = look(tmp_path, CODEC, sample=sample, iterate=True)
    text = page(tmp_path, record)
    assert "<img" not in text and "](http" not in text and "</details>" not in text
    # Such a value is not put into an experiment at all.
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "no_new_experiment"
    assert any("`region`" in line["why"] for line in trail["not_run"])


def test_the_validator_refuses_a_value_with_markup_in_it(tmp_path):
    sample = regions(tmp_path / "s", MARKUP)
    spec = matched_spec()
    spec["unit"] = "batch"
    spec["ask"] = asks_of(CODEC)[0]
    spec["question"] = (
        "Counting each `batch` once, only where `region` is one of the values every option "
        "has: does one option of `codec` have a lower `latency` than the others?"
    )
    spec["steps"] = [
        {"op": "among", "file": "data.csv", "column": "region", "values": [MARKUP]},
        {"op": "label", "as": "g", "file": "data.csv", "column": "codec"},
        {"op": "value", "as": "y", "file": "data.csv", "column": "latency", "reduce": "median"},
        {"op": "compare", "by": "g", "y": "y"},
    ]
    spec["prediction"] = {"direction": "either", "text": "One codec is lower."}
    found = vet.check(spec, asks_of(CODEC), files_of(sample))
    assert any("values" in problem for problem in found), found
    # The same experiment with a plain value is passed.
    plain = regions(tmp_path / "p", "common")
    spec["steps"][0]["values"] = ["common"]
    assert vet.check(spec, asks_of(CODEC), files_of(plain)) == []


def test_the_interpreter_counts_only_rows_with_an_option_and_a_number(tmp_path):
    # One more stint, made of a row with a time and no setup and a row with a
    # setup and no time: it has nothing to compare and is not a unit of A.
    sample = blocks(tmp_path / "s", NARROW)
    with (sample / "laps.csv").open("a", newline="") as handle:
        csv.writer(handle).writerows([[81, 17, "", 40, 100.0], [82, 17, "A", 40, ""]])
    measure = machine.analyse(matched_spec(), str(sample))
    assert {g["name"]: g["units"] for g in measure["groups"]} == {"A": 4, "B": 4}
    assert measure["population"]["rows"] == 80 and measure["population"]["kept"] == 40
    facts = iterate.structure(recipe.tables(files_of(sample)), "laps.csv", "setup", "lap_time_s")
    assert facts is not None and facts["unit"]["per_option"] == {"A": 4, "B": 4}


@needs_cell
def test_an_experiment_found_confounded_is_not_handed_on_as_supported(tmp_path):
    sample = blocks(tmp_path / "s", NO_OVERLAP, effect=0.0, burn=0.5)
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    entry = record["handoff"]["experiments"][0]
    assert entry["id"] == "per-block" and entry["confounded_by"] == ["fuel_l"]
    assert entry["state"] == "withheld" and "`fuel_l`" in entry["text"]


@needs_cell
def test_rows_matched_on_shared_values_are_not_called_alike_in_range(tmp_path):
    record = look(tmp_path, CODEC, sample=regions(tmp_path / "s", "common"), iterate=True)
    trail = record["iteration"]
    assert trail["rounds"][0]["trial"]["verdict"]["state"] == "supported"
    assert not any("alike in range" in text for text in trail["uncertainties"])


@needs_cell
def test_an_outcome_with_a_cell_that_is_no_number_is_not_designed_for(tmp_path):
    # A written plan names the outcome, and one of its cells is not a number.
    sample = two_samples(tmp_path / "s")
    text = (sample / "laps.csv").read_text().splitlines()
    text[3] = text[3].rsplit(",", 1)[0] + ",n/a"
    (sample / "laps.csv").write_text("\n".join(text) + "\n")
    record = look(tmp_path, TWO, sample=sample, plan=two_plan(), iterate=True)
    trail = record["iteration"]
    # No experiment is drafted that the validator would have to refuse.
    assert [step["trial"]["status"] for step in trail["rounds"]] == ["observed"]
    assert trail["rounds"][0]["binding"]["population"]["file"] == "tyres.csv"
    assert trail["stop"]["reason"] == "missing_data"
    assert any("`lap_time_s`" in need and "not a number" in need for need in trail["needs"])
    assert [found["prefer"] for found in trail["decisions"]] == [None, "soft"]


# ---- 13. found in review, round 2 ---------------------------------------------------------------


def burning(folder: Path, effect: float = 0.0) -> Path:
    """Fuel burns off by a litre a lap, and A always starts on more. Lap time
    depends only on how many laps the tyres have done in the stint, which no
    column records. The rows at a shared fuel level are the last laps of A's
    stints and the first laps of B's."""
    rng = random.Random(11)
    rows: list[list[Any]] = []
    for stint, setup in enumerate("ABBABAABABBAABAB", 1):
        for done in range(10):
            fuel = (50 if setup == "A" else 45) - done
            time_s = 100 + 0.10 * done + (effect if setup == "B" else 0) + rng.uniform(-0.03, 0.03)
            rows.append([len(rows) + 1, stint, setup, fuel, round(time_s, 3)])
    return table(folder, "laps.csv", ["lap", "stint", "setup", "fuel_l", "lap_time_s"], rows)


@needs_cell
def test_rows_that_are_parts_of_units_are_not_compared_as_units(tmp_path):
    record = look(tmp_path, RACE, sample=burning(tmp_path / "s"), iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "missing_data"
    assert trail["decisions"][0]["prefer"] is None
    assert record["analysis"]["recommendation"]["alternative"] is None
    assert any("part" in line["why"] and "`stint`" in line["why"] for line in trail["not_run"])
    assert any("whole" in need for need in trail["needs"])


def test_the_validator_refuses_a_restriction_that_cuts_units_apart(tmp_path):
    spec = matched_spec(41.0, 45.0)
    spec["question"] = spec["question"].replace("40 and 45", "41 and 45")
    found = vet.check(spec, asks_of(RACE), files_of(burning(tmp_path / "s")))
    assert any("whole" in problem and "`stint`" in problem for problem in found), found


def test_the_option_goes_with_a_plan_that_lists_items(tmp_path):
    folder = next(iter(discovery.samples().values()))
    done = discovery.investigate(
        discovery.DEMO_PROBLEM, sample=folder, out=tmp_path / "r", iterate=True
    )
    assert done.kind == "report" and done.record is not None
    assert done.record["iteration"]["rounds"] == []
    assert done.record["handoff"]["iteration"]["stop"]["reason"] == "no_new_experiment"
    text = (tmp_path / "r" / done.record["id"] / "report.md").read_text()
    assert "How the investigation went" in text


def four_conditions(folder: Path) -> Path:
    rng = random.Random(3)
    rows: list[list[Any]] = []
    for stint, setup in enumerate("ABBABAABABBAABABABBABAABABBAABAB", 1):
        shared = stint % 2 == 0 or stint % 4 == 1
        levels = [40, 20, 5, 90] if shared else [70, 35, 9, 99] if setup == "A" else [10, 5, 1, 80]
        luck = rng.uniform(-0.04, 0.04)
        for _ in range(4):
            time_s = 100 + (0.4 if setup == "B" else 0) + luck + rng.uniform(-0.04, 0.04)
            rows.append(
                [len(rows) + 1, stint, setup, *levels, round(time_s + sum(levels) / 100, 3)]
            )
    header = ["lap", "stint", "setup", "fuel_l", "tyre_age", "wing", "track_temp", "lap_time_s"]
    return table(folder, "laps.csv", header, rows)


@needs_cell
def test_more_restrictions_than_an_experiment_may_carry_are_not_designed(tmp_path):
    assert iterate.MOST_KEEPS == vet.MAX_KEEPS == machine.MAX_KEEPS
    record = look(tmp_path, RACE, sample=four_conditions(tmp_path / "s"), iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["used"]["checks"] == 0
    assert trail["stop"]["reason"] == "no_new_experiment"
    assert any("4" in line["why"] and "3" in line["why"] for line in trail["not_run"])


@needs_cell
def test_a_column_that_groups_only_the_rows_kept_is_not_left_to_the_validator(tmp_path):
    # Among the stints at a shared fuel level each day has one setup, two stints
    # a day, in a mixed order. Among the others a day has both.
    rng = random.Random(5)
    shared = [("AB"[day % 2], level, day + 1) for day in range(6) for level in (40, 45)]
    other = [
        (setup, level + 5 * (day % 3), day + 1)
        for day in range(6)
        for setup, level in (("A", 70), ("B", 10))
    ]
    rows: list[list[Any]] = []
    for stint, (setup, level, day) in enumerate(
        [entry for pair in zip(shared, other, strict=True) for entry in pair], 1
    ):
        luck = rng.uniform(-0.04, 0.04)
        for _ in range(4):
            time_s = 100 + 0.03 * (level - 40) + luck + rng.uniform(-0.04, 0.04)
            rows.append([len(rows) + 1, f"s{stint}", setup, level, day, round(time_s, 3)])
    header = ["lap", "stint", "setup", "fuel_l", "day", "lap_time_s"]
    record = look(
        tmp_path, RACE, sample=table(tmp_path / "s", "laps.csv", header, rows), iterate=True
    )
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "missing_data"
    assert any("`day`" in line["why"] for line in trail["not_run"])


@needs_cell
def test_a_column_whose_name_an_experiment_may_not_carry_is_not_designed_for(tmp_path):
    sample = blocks(
        tmp_path / "s", NARROW, header=("lap", "stint", "setup", "fuel [l]", "lap_time_s")
    )
    record = look(tmp_path, RACE, sample=sample, iterate=True)
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "no_new_experiment"
    assert any("name" in line["why"] for line in trail["not_run"])


@needs_cell
def test_more_units_than_the_interpreter_counts_are_not_designed_for(tmp_path):
    assert iterate.MOST_UNITS == machine.MAX_UNITS
    rng = random.Random(8)
    rows: list[list[Any]] = []
    for run in range(1, 1201):
        setup = rng.choice("AB")
        if rng.random() < 0.6:
            level = rng.choice([40, 45])
        else:
            level = rng.choice([60, 70, 80]) if setup == "A" else rng.choice([10, 20])
        luck = rng.uniform(-0.04, 0.04)
        for _ in range(2):
            time_s = 100 + (0.4 if setup == "B" else 0) + 0.03 * (level - 40) + luck
            rows.append([len(rows) + 1, f"run{run}", setup, level, round(time_s, 3)])
    header = ["lap", "stint", "setup", "fuel_l", "lap_time_s"]
    record = look(
        tmp_path, RACE, sample=table(tmp_path / "s", "laps.csv", header, rows), iterate=True
    )
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "no_new_experiment"
    assert any("500" in line["why"] for line in trail["not_run"])


@needs_cell
def test_the_population_is_the_rows_that_were_counted(tmp_path):
    # Two rows of every six carry no stint: they are in no unit and are not counted.
    rng = random.Random(4)
    rows: list[list[Any]] = []
    for stint, (setup, level) in enumerate(NARROW, 1):
        luck = rng.uniform(-0.04, 0.04)
        for part in range(6):
            time_s = 100 + (0.4 if setup == "B" else 0) + 0.03 * (level - 40) + luck
            name = f"s{stint}" if part % 3 else ""
            rows.append([len(rows) + 1, name, setup, level, round(time_s + part / 1000, 3)])
    header = ["lap", "stint", "setup", "fuel_l", "lap_time_s"]
    record = look(
        tmp_path, RACE, sample=table(tmp_path / "s", "laps.csv", header, rows), iterate=True
    )
    step = record["iteration"]["rounds"][0]
    assert step["trial"]["status"] == "observed"
    assert step["binding"]["population"]["rows"] == 96
    assert step["binding"]["population"]["kept"] == 32
    assert record["iteration"]["questions"][0]["kept"] == 32
    assert "48 of 96" not in page(tmp_path, record)


@needs_cell
def test_rows_that_are_their_own_units_need_as_many_as_the_table_check(tmp_path):
    # No column groups the rows, and four of each setup share a fuel level: the
    # table check on matched rows says too few (it needs five).
    rng = random.Random(1)
    plan = "A40 B40 B15 A70 B45 A45 A75 B10 A40 B41 B20 A80 B44 A45 A70 B15 A72 B12 A66 B8 A77 B18"
    rows = [
        [
            f"r{run}",
            entry[0],
            int(entry[1:]),
            round(100 + 0.4 * (entry[0] == "B") + rng.uniform(-0.1, 0.1), 3),
        ]
        for run, entry in enumerate(plan.split(), 1)
    ]
    header = ["run", "setup", "fuel_l", "lap_time_s"]
    record = look(
        tmp_path, RACE, sample=table(tmp_path / "s", "laps.csv", header, rows), iterate=True
    )
    trail = record["iteration"]
    assert trail["rounds"] == [] and trail["stop"]["reason"] == "missing_data"
    assert trail["decisions"][0]["prefer"] is None
    assert "Prefer" not in record["analysis"]["recommendation"]["text"]
    assert any("1 more" in need for need in trail["needs"])


def replayed(saved: dict[str, Any]) -> dict[str, Any]:
    context = {
        key: saved[key] for key in ("research", "asks", "citations", "experiments", "iteration")
    }
    return compare.analyse(saved["plan"], saved["checks"], saved["observations"], context)


@needs_cell
def test_a_replay_goes_by_what_the_experiment_counted_not_by_what_the_record_says_it_did(tmp_path):
    record = look(tmp_path, RACE, sample=blocks(tmp_path / "s", NARROW), iterate=True)
    saved = json.loads((tmp_path / "reports" / record["id"] / "report.json").read_text())
    # The rows a verdict is said to be about, widened in the record only.
    forged = copy.deepcopy(saved)
    forged["iteration"]["rounds"][0]["binding"]["population"] = {
        "file": "laps.csv",
        "rows": 80,
        "kept": 80,
        "where": [{"column": "fuel_l", "low": 10.0, "high": 80.0}],
    }
    scope = replayed(forged)["iteration"]["decisions"][0]["scope"]
    assert "40 of 80" in scope and "between 40 and 45" in scope
    # The verdict printed with the experiment is worked out again too.
    forged = copy.deepcopy(saved)
    for group in forged["iteration"]["rounds"][0]["trial"]["measure"]["groups"]:
        group["units"] = 3
    forged["analysis"] = replayed(forged)
    assert "**Supported.**" not in report.render(forged)


@needs_cell
def test_a_round_belongs_to_the_comparison_its_experiment_made(tmp_path):
    sample = two_samples(tmp_path / "s")
    record = look(tmp_path, TWO, sample=sample, plan=two_plan(), iterate=True, max_rounds=1)
    saved = json.loads((tmp_path / "reports" / record["id"] / "report.json").read_text())
    forged = copy.deepcopy(saved)
    forged["iteration"]["rounds"][0]["place"] = {
        "file": "tyres.csv",
        "by": "tyre",
        "outcome": "wear_rate",
    }
    found = replayed(forged)["iteration"]["decisions"]
    assert [entry["prefer"] for entry in found] == ["A", None]


def test_the_validator_answers_for_a_restricted_comparison_with_no_value_step(tmp_path):
    rows = [
        [stint, "AB"[stint % 2], part, [0, 1, 5, 5, 1, 0][part], 40]
        for stint in range(1, 13)
        for part in range(6)
    ]
    sample = table(tmp_path / "s", "laps.csv", ["stint", "setup", "t_s", "brake", "fuel_l"], rows)
    asks = ["Which setup gives a lower brake fall time across my stints?"]
    spec = {
        "language": "forge-experiment/2",
        "id": "x",
        "ask": asks[0],
        "question": "Per `stint`: does `setup` change the fall time of `brake`?",
        "unit": "stint",
        "steps": [
            {"op": "within", "file": "laps.csv", "column": "fuel_l", "low": 40.0, "high": 40.0},
            {"op": "label", "as": "g", "file": "laps.csv", "column": "setup"},
            {
                "op": "feature",
                "as": "y",
                "file": "laps.csv",
                "signal": "brake",
                "along": "t_s",
                "measure": "fall_time",
            },
            {"op": "compare", "by": "g", "y": "y"},
        ],
        "prediction": {"direction": "either", "text": "one is lower"},
        "decide": dict(recipe.COMPARE),
        "controls": list(recipe.CONTROLS),
    }
    assert vet.check(spec, asks, files_of(sample))
    del spec["steps"][0]
    assert isinstance(vet.check(spec, asks, files_of(sample)), list)


@needs_cell
def test_one_comparison_s_refused_experiment_does_not_end_the_rounds_for_another(tmp_path):
    folder = blocks(tmp_path / "s", CLEAN, effect=-0.8)
    sample = blocks(
        folder,
        NARROW,
        name="tyres.csv",
        header=("lap", "stint", "tyre", "fuel_l", "wear_rate"),
        options=("soft", "hard"),
        seed=8,
    )
    single = look(tmp_path, TWO, sample=sample, plan=two_plan())
    trials = copy.deepcopy(single["experiments"])
    first = next(
        trial for trial in trials if lab._comparison(trial) == ("laps.csv", "setup", "lap_time_s")
    )
    first.update(status="invalid", measure=None, detail="refused for the test", problems=["x"])
    trail = iterate.run(
        asks_of(TWO),
        files_of(sample),
        single["checks"],
        single["observations"],
        trials,
        rounds=3,
        seconds=60.0,
        checks_left=4,
        max_checks=8,
    )
    assert [step["binding"]["population"]["file"] for step in trail["rounds"]] == ["tyres.csv"]
