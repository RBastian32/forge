"""The experiment and the advice are bound to the same comparison.

An experiment is drafted first for the exact comparison (file, options,
outcome) the row-by-row advice rests on. A verdict changes only the
conclusions that rest on the comparison it tested: every comparison of an
approach counts, and an approach that rests on another comparison is kept.
"""

from __future__ import annotations

import csv
import random
from pathlib import Path
from typing import Any

from forge.discovery import lab, machine, recipe, triage, vet, weigh

GOAL = "Compare feed and weight with syrup and fondant"
A = ("a.csv", "feed", "weight")
B = ("b.csv", "kind", "weight")


def table(folder: Path, name: str, header: list[str], rows: list[list[Any]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return folder


def yards(
    folder: Path, name: str, column: str, options: tuple[str, str], effect: float, seed: int
) -> Path:
    """Eight yards an option, four rows a yard. ``effect`` is what the second
    option adds to every row of its yards."""
    rng = random.Random(seed)
    rows = []
    for yard in range(1, 17):
        option = options[yard % 2]
        for _ in range(4):
            weight = 20 + (effect if option == options[1] else 0.0) + rng.uniform(-0.4, 0.4)
            rows.append([f"{name[0]}{yard}", option, round(weight, 2)])
    return table(folder, name, ["yard", column, "weight"], rows)


def sample(tmp_path: Path, a_effect: float = 0.0, b_effect: float = 0.0) -> Path:
    folder = yards(tmp_path / "s", "a.csv", "feed", ("plain", "rich"), a_effect, 1)
    return yards(folder, "b.csv", "kind", ("syrup", "fondant"), b_effect, 2)


def said(place: tuple[str, str, str], lowest: str) -> dict[str, Any]:
    """What a row-by-row probe measured, as far as the binding reads it."""
    return {
        "kind": "compare",
        "file": place[0],
        "by": place[1],
        "outcome": place[2],
        "enough": True,
        "apart": True,
        "level": False,
        "lowest": lowest,
    }


def compares(spec: dict[str, Any]) -> tuple[str, str, str]:
    label = next(step for step in spec["steps"] if step["op"] == "label")
    value = next(step for step in spec["steps"] if step["op"] == "value")
    return label["file"], label["column"], value["column"]


def drafts(folder: Path, prior: list[dict[str, Any]]) -> list[dict[str, Any]]:
    files = {p.name: p.read_bytes() for p in folder.iterdir()}
    return recipe.draft(triage.triage(GOAL).asks, files, prior)


def trial(folder: Path, place: tuple[str, str, str], lowest: str) -> dict[str, Any]:
    """The experiment for one comparison, carried out in this process."""
    spec = next(s for s in drafts(folder, [said(place, lowest)]) if compares(s) == place)
    measure = machine.analyse(spec, str(folder))
    return {"id": spec["id"], "spec": spec, "status": "observed", "measure": measure, "detail": ""}


def way(ident: str, *rests: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": ident,
        "name": f"Approach {ident}",
        "checks": [f"{ident}-rows"],
        "observed": [f"{ident}-rows"],
        "status": "consistent",
        "evidence": "Row by row it held.",
        "compared": [
            {k: m[k] for k in ("file", "by", "outcome", "lowest", "apart", "level")} for m in rests
        ],
    }


def analysis(ways: list[dict[str, Any]], result: dict[str, Any]) -> dict[str, Any]:
    return {
        "alternatives": ways,
        "recommendation": {
            "alternative": ways[0]["id"],
            "text": f"{ways[0]['name']}.",
            "cross_checked": False,
            "checks": ways[0]["observed"],
        },
        "result": {**result, "rows": 64, "kept": 64, "matched_on": [], "groups": []},
        "changed": [],
        "unknowns": [],
        "next_check": "",
        "experiments": [],
    }


# ---- the experiment is drafted for the comparison behind the advice --------------------------


def test_the_comparison_the_rows_measured_is_drafted_first(tmp_path):
    folder = sample(tmp_path)
    files = {p.name: p.read_bytes() for p in folder.iterdir()}
    asks = triage.triage(GOAL).asks
    # Left to itself the generator prefers the table whose options the request names.
    assert compares(drafts(folder, [])[0]) == B
    found = drafts(folder, [said(A, "rich")])
    assert compares(found[0]) == A
    assert found[0]["prediction"].get("option") == "rich"
    assert vet.check(found[0], asks, files) == []


def test_every_measured_comparison_gets_its_own_experiment_in_order(tmp_path):
    folder = sample(tmp_path)
    found = drafts(folder, [said(A, "rich"), said(B, "syrup"), said(A, "rich")])
    assert [compares(s) for s in found[:2]] == [A, B]
    assert len({s["id"] for s in found}) == len(found) <= recipe.MAX_DRAFTS
    assert [s["prediction"].get("option") for s in found[:2]] == ["rich", "syrup"]


def test_a_measured_comparison_that_cannot_be_drafted_does_not_stop_the_others(tmp_path):
    folder = sample(tmp_path)
    gone = said(("missing.csv", "feed", "weight"), "rich")
    words = said(("a.csv", "feed", "yard"), "rich")
    found = drafts(folder, [gone, words, said(A, "rich")])
    assert compares(found[0]) == A


# ---- a verdict touches only what rests on the comparison it tested ---------------------------


def test_an_approach_that_rests_on_another_comparison_is_kept(tmp_path):
    folder = sample(tmp_path)
    held = analysis([way("a", said(A, "rich")), way("b", said(B, "syrup"))], said(A, "rich"))
    lab.revise(held, [trial(folder, A, "rich")])
    first, second = held["alternatives"]
    assert held["experiments"][0]["state"] != "supported"
    assert held["recommendation"]["alternative"] is None and held["result"] is None
    assert first["status"] == "withdrawn"
    assert second["status"] == "consistent" and "Withdrawn" not in second["evidence"]
    assert "Approach b" in held["recommendation"]["text"]
    assert [c["kind"] for c in held["changed"]] == ["experiment"]


def test_an_earlier_comparison_of_the_same_approach_withdraws_it(tmp_path):
    folder = sample(tmp_path)
    # The approach rests on both comparisons, and the last one is the summary.
    held = analysis([way("a", said(A, "rich"), said(B, "syrup"))], said(B, "syrup"))
    lab.revise(held, [trial(folder, A, "rich")])
    assert held["recommendation"]["alternative"] is None and held["result"] is None
    assert held["alternatives"][0]["status"] == "withdrawn"
    assert "`weight`" in held["recommendation"]["text"]
    assert "`rich`" in held["recommendation"]["text"]


def test_an_experiment_on_another_comparison_leaves_the_advice_alone(tmp_path):
    folder = sample(tmp_path)
    held = analysis([way("a", said(A, "rich"))], said(A, "rich"))
    before = held["recommendation"]["text"]
    lab.revise(held, [trial(folder, B, "syrup")])
    assert held["recommendation"]["alternative"] == "a" and held["result"] is not None
    assert held["recommendation"]["text"] == before
    assert held["alternatives"][0]["status"] == "consistent" and held["changed"] == []
    # What the advice rests on was not tested, and the report says so.
    assert any("a.csv" in text and "feed" in text for text in held["unknowns"])


def test_a_supported_experiment_on_another_comparison_does_not_back_the_advice(tmp_path):
    folder = sample(tmp_path, b_effect=-3.0)
    held = analysis([way("a", said(A, "rich"))], said(A, "rich"))
    before = held["recommendation"]["text"]
    lab.revise(held, [trial(folder, B, "fondant")])
    assert held["experiments"][0]["state"] == "supported"
    assert held["recommendation"]["text"] == before


def test_the_experiment_that_agrees_keeps_the_advice_and_every_approach(tmp_path):
    folder = sample(tmp_path, a_effect=-3.0)
    held = analysis([way("a", said(A, "rich")), way("b", said(B, "syrup"))], said(A, "rich"))
    lab.revise(held, [trial(folder, A, "rich")])
    assert held["experiments"][0]["state"] == "supported"
    assert (
        held["recommendation"]["alternative"] == "a" and "agrees" in held["recommendation"]["text"]
    )
    assert [w["status"] for w in held["alternatives"]] == ["consistent", "consistent"]
    assert not any("a.csv" in text and "No experiment" in text for text in held["unknowns"])


def test_a_withdrawn_comparison_is_not_revived_by_an_experiment_on_another(tmp_path):
    folder = sample(tmp_path, b_effect=-3.0)
    held = analysis([way("a", said(A, "rich")), way("b", said(B, "fondant"))], said(A, "rich"))
    lab.revise(held, [trial(folder, A, "rich"), trial(folder, B, "fondant")])
    text = held["recommendation"]["text"]
    assert held["recommendation"]["alternative"] is None
    assert [w["status"] for w in held["alternatives"]] == ["withdrawn", "consistent"]
    # The second experiment is about `kind` in b.csv, and is said to be.
    assert "does tell them apart" not in text or "b.csv" in text


# ---- the analysis says which comparisons each approach rests on ------------------------------


def measured(place: tuple[str, str, str], lowest: str, highest: str) -> dict[str, Any]:
    return {
        **said(place, lowest),
        "highest": highest,
        "differing": [],
        "matched_on": [],
        "rows": 64,
        "kept": 64,
        "pairs": 1024,
        "pairs_lower": 1000,
        "groups": [
            {"name": lowest, "rows": 32, "median": 19.0},
            {"name": highest, "rows": 32, "median": 21.0},
        ],
    }


def test_each_approach_lists_every_comparison_it_rests_on():
    plan = {"alternatives": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]}
    checks = [
        {"id": "a1", "via": "a"},
        {"id": "a2", "via": "a"},
        {"id": "b1", "via": "b"},
    ]
    rows = {
        "a1": {"check": "a1", "status": "observed", "measure": measured(A, "rich", "plain")},
        "a2": {"check": "a2", "status": "observed", "measure": measured(B, "syrup", "fondant")},
        "b1": {"check": "b1", "status": "observed", "measure": measured(B, "syrup", "fondant")},
    }
    first, second = weigh._ways(plan, checks, rows, {})
    assert [(m["file"], m["by"], m["outcome"]) for m in first["compared"]] == [A, B]
    assert [(m["file"], m["by"], m["outcome"]) for m in second["compared"]] == [B]
    assert first["compared"][0]["lowest"] == "rich" and first["compared"][0]["apart"] is True
