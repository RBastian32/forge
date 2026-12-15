"""Generated experiments, end to end: draft, vet, confine, run, judge, revise.

For a sample of tables, ``run`` drafts the experiments that the request and the
tables call for (``recipe``), has each one checked by the validator (``vet``),
proves that the cell is closed (``cell``), runs what passed, and judges every
result by the rule the experiment fixed before it ran. ``revise`` then holds
the investigation's recommendation against what the experiments found.

Each experiment ends in one of these states, and the words say which:

- *supported* or *contradicted*: enough units, an effect as strong as the rule
  asked for, rarer by chance than the rule allowed, and every control passed.
  It is an association in one sample, and is called that.
- *not shown*: enough units, the controls passed, and chance does as well. This
  is not evidence that there is no effect.
- *inconclusive*: too few units, an effect weaker than the rule asked for, or a
  sample in which even a planted effect could not be found.
- *control failed*: the factor moved with the order of recording. Whatever was
  seen cannot be told apart from what else changed meanwhile, so nothing is
  concluded and a recommendation that rested on it is withheld.
- *not run*: the validator refused it, the cell could not be shown to be
  closed, or it failed or ran out of time. The experiment is still shown.

Nothing here decides what is true about the subject. It applies the rule.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from forge.discovery import cell, experiment, recipe, vet
from forge.discovery.compare import code, names, safe

Row = dict[str, Any]
TIME_LIMIT = 20.0
# How strongly a factor may go with the order of recording before the result is withheld.
DRIFT = 0.5
# The table checks shorten an option's name to this many characters: two names
# are the same option when they agree that far.
NAME = 80
ONE_SAMPLE = (
    "This is an association in one sample, not a test of cause: something that was not recorded "
    "may go with both."
)


def _share(chance: float, shuffles: int) -> str:
    """A chance as a person would say it: so many of the shuffles."""
    as_good = max(0, round(chance * (shuffles + 1)) - 1)
    return f"{as_good} of {shuffles} shuffles did as well"


def _names(spec: Row) -> tuple[str, str]:
    """What the experiment relates, in the words of its columns."""
    made = {step["as"]: step for step in spec["steps"][:-1] if "as" in step}
    last = spec["steps"][-1]
    first = made.get(last.get("x") or last.get("by"), {})
    second = made.get(last.get("y"), {})
    if first.get("op") == "feature":
        factor = f"{first.get('measure')} of {code(first.get('signal'))}"
    else:
        factor = code(first.get("column"))
    return factor, code(second.get("column"))


def verdict(spec: Row, status: str, measure: Row | None, detail: str) -> Row:
    """The state of one experiment, in words, with the next thing to do and
    what it leaves untested. Judged from the rule in the experiment and the
    numbers alone."""
    unit = code(spec["unit"])
    factor, outcome = _names(spec)
    relating = spec["steps"][-1]["op"] == "relate"
    untested = [
        f"Whether changing {factor} on purpose changes {outcome}: only a trial can show that.",
        "Whether it holds in another sample.",
    ]
    if status != "observed" or measure is None:
        why = {
            "invalid": f"The validator refused it ({detail}), so nothing was executed",
            "blocked": f"The cell it would run in could not be verified as closed ({detail}), so "
            "nothing was executed",
            "timeout": f"It was stopped before it finished ({detail})",
        }.get(status, f"It gave no result ({detail})")
        return {
            "state": "not_run",
            "text": f"{why}. Nothing is concluded from it.",
            "next": "Run it on a system where the cell can be verified (macOS), or carry out the "
            "experiment shown here by hand."
            if status == "blocked"
            else "Correct the experiment, or write an investigation plan for this question.",
            "untested": [f"Everything this experiment asks: {safe(spec['question'])}", *untested],
        }
    decide = spec["decide"]
    units, effect, chance = measure["units"], measure["effect"], measure["chance"]
    shuffles = decide["shuffles"]
    planted, order = measure["controls"]["planted"], measure["controls"]["order"]
    if relating:
        short = units < decide["min_units"]
        need = (
            f"at least {decide['min_units']} different values of {unit} are needed, and there "
            f"are {units}"
        )
        more = f"Record at least {decide['min_units']} different values of {unit}"
    else:
        sizes = [group["units"] for group in measure["groups"]]
        short = not sizes or min(sizes) < decide["min_units"]
        had = " and ".join(str(size) for size in sizes) or "none"
        need = (
            f"at least {decide['min_units']} different values of {unit} for each option are "
            f"needed, and there are {had}"
        )
        more = f"Record at least {decide['min_units']} different values of {unit} for each option"
    seen = _seen(spec, measure)
    if short:
        return {
            "state": "inconclusive",
            "text": f"Too few to count, by the rule fixed beforehand: {need}. {seen} However "
            "clear that looks, it is too few to tell from chance.",
            "next": f"{more}, in a mixed order, and run this again.",
            "untested": untested,
        }
    wanted_option = str(spec["prediction"].get("option", ""))[:NAME]
    if (
        not relating
        and wanted_option
        and wanted_option not in {str(group["name"])[:NAME] for group in measure["groups"]}
    ):
        return {
            "state": "inconclusive",
            "text": f"The prediction was about {code(wanted_option)}, and no {unit} of it has a "
            f"usable {outcome}: it could not be compared, so it is neither borne out nor "
            f"contradicted. Among the others: {seen}",
            "next": f"Record {outcome} for {code(wanted_option)} too, and run this again.",
            "untested": untested,
        }
    found = (
        planted["effect"] is not None
        and abs(planted["effect"]) >= decide["strength"]
        and planted["chance"] <= decide["chance"]
    )
    if not found:
        why = (
            f"{factor} hardly varies between the values of {unit}"
            if planted["effect"] is None
            else f"with {units} values of {unit}, chance alone does as well as a perfect result "
            f"({_share(planted['chance'], shuffles)})"
        )
        return {
            "state": "inconclusive",
            "text": f"This sample could not have shown an effect even if there were one: an "
            f"effect planted on purpose was not found, because {why}. So nothing is concluded.",
            "next": f"{more} that differ in {factor}, and run this again.",
            "untested": untested,
        }
    drifted = (
        order["effect"] is not None
        and abs(order["effect"]) >= (DRIFT if relating else decide["strength"])
        and order["chance"] <= decide["chance"]
    )
    if drifted:
        how = (
            f"correlation {order['effect']:.2f} with the order"
            if relating
            else f"one option came before, or after, the others in {order['effect']:.0%} of "
            "the pairings"
        )
        return {
            "state": "control_failed",
            "text": f"A control failed, so nothing is concluded. {factor[0].upper()}{factor[1:]} "
            f"moved with the order of recording ({how}), so what was seen cannot be told apart "
            f"from anything else that changed over that time. What was seen: {seen}",
            "next": f"Record again with {factor} varied in a mixed order, not earlier against "
            "later, and run this again.",
            "untested": untested,
        }
    strong = effect is not None and abs(effect) >= decide["strength"]
    rare = chance <= decide["chance"]
    if strong and rare:
        wanted = spec["prediction"]["direction"]
        if relating:
            agrees = wanted in ("either", "positive" if effect > 0 else "negative")
        else:
            agrees = wanted == "either" or wanted_option == str(measure["direction"])[:NAME]
        return {
            "state": "supported" if agrees else "contradicted",
            "text": f"{seen} The controls passed: a planted effect was found, and {factor} did "
            f"not move with the order of recording. "
            + ("" if agrees else "This is the opposite of what was predicted. ")
            + ONE_SAMPLE,
            "next": f"Run a trial: change {factor} on purpose, in a mixed order, and see whether "
            f"{outcome} follows.",
            "untested": untested,
        }
    if rare:
        return {
            "state": "inconclusive",
            "text": f"{seen} That is weaker than the rule fixed beforehand asks for "
            f"({decide['strength']:g}), though chance rarely does as well. So nothing is "
            "concluded.",
            "next": f"{more[0].upper()}{more[1:]} over a wider range of {factor}, and run this "
            "again.",
            "untested": untested,
        }
    return {
        "state": "not_shown",
        "text": f"{seen} Chance does as well, so no effect was shown. A planted effect was found "
        "in this sample, so the experiment could have shown one. This is not evidence that there "
        "is none: a small effect can hide in this few units.",
        "next": f"{more[0].upper()}{more[1:]} over a wider range of {factor} before ruling it out.",
        "untested": untested,
    }


def _seen(spec: Row, measure: Row) -> str:
    """What the numbers were, in a sentence."""
    unit = code(spec["unit"])
    factor, outcome = _names(spec)
    shuffles = spec["decide"]["shuffles"]
    if measure["effect"] is None:
        return f"Nothing could be computed over {measure['units']} values of {unit}."
    if spec["steps"][-1]["op"] == "relate":
        way = "lower" if measure["effect"] < 0 else "higher"
        return (
            f"Over {measure['units']} values of {unit}, a larger {factor} went with a "
            f"{way} {outcome} (rank correlation {measure['effect']:.2f}; "
            f"{_share(measure['chance'], shuffles)})."
        )
    sizes = ", ".join(f"{code(g['name'])} {g['units']}" for g in measure["groups"])
    return (
        f"Counting each {unit} once ({sizes}), {code(measure['direction'])} had the lower "
        f"{outcome} in {measure['pairs_lower']} of {measure['pairs']} pairings "
        f"({_share(measure['chance'], shuffles)})."
    )


def run(
    asks: list[str],
    files: dict[str, bytes],
    prior: list[Row],
    *,
    time_limit: float = TIME_LIMIT,
    say: Callable[[str], None] | None = None,
) -> list[Row]:
    """Draft, vet, confine, run and judge. Always returns every experiment that
    was drafted, with what became of it."""
    tell = say or (lambda line: None)
    return [
        attempt(spec, asks, files, time_limit, tell) for spec in recipe.draft(asks, files, prior)
    ]


OUT_OF_TIME = "the time shared with the other checks ran out before it could be run"


def attempt(
    spec: Row,
    asks: list[str],
    files: dict[str, bytes],
    time_limit: float,
    tell: Callable[[str], None],
    left: Callable[[], float] | None = None,
) -> Row:
    """One drafted experiment through the validator, the proof of the cell and
    the run, with its verdict. Nothing runs that the validator refused, and
    nothing runs in a cell that was not just shown to be closed.

    ``left`` says how many seconds remain of a limit shared with other work. It
    is asked after each stage: when none remain the experiment is not executed,
    and the run itself gets no more than what remains."""
    trial: Row = {
        "id": spec.get("id", ""),
        "spec": spec,
        "explained": "",
        "rule": "",
        "problems": vet.check(spec, asks, files),
        "status": "",
        "detail": "",
        "isolation": None,
        "measure": None,
        "seconds": 0.0,
        "fingerprint": experiment._digest(files),
    }
    tell(f"Experiment {code(trial['id'])}: {safe(spec.get('question', ''))}")
    if trial["problems"]:
        trial.update(status="invalid", detail="; ".join(trial["problems"])[:600])
        tell(f"    refused by the validator: {safe(trial['detail'])}")
    else:
        trial["explained"], trial["rule"] = recipe.explain(spec), recipe.rule(spec)
        # The walls are tested before every run, not once for all of them.
        proof: Row | None = None
        closed = ""
        spent = left is not None and left() <= 0
        try:
            proof = None if spent else cell.verify()
        except cell.Unenforced as exc:
            closed = str(exc)
        if spent:
            trial.update(status="timeout", detail=OUT_OF_TIME)
            tell(f"    not run: {OUT_OF_TIME}")
        elif proof is None:
            trial.update(status="blocked", detail=closed)
            tell(f"    not run: the cell could not be verified ({safe(closed)})")
        else:
            trial["isolation"] = proof
            remaining = time_limit if left is None else min(time_limit, left())
            if remaining <= 0:
                trial.update(status="timeout", detail=OUT_OF_TIME)
                tell(f"    not run: {OUT_OF_TIME}")
            else:
                _execute(trial, files, remaining)
    trial["verdict"] = verdict(spec, trial["status"], trial["measure"], trial["detail"])
    if trial["status"] == "observed":
        tell(f"    {trial['verdict']['state'].replace('_', ' ')}: {trial['verdict']['text']}")
    return trial


def _execute(trial: Row, files: dict[str, bytes], time_limit: float) -> None:
    try:
        done = cell.run(trial["spec"], files, time_limit)
    except cell.Unenforced as exc:
        trial.update(status="blocked", detail=str(exc))
        return
    trial["seconds"] = done["seconds"]
    if done["status"] != "done":
        trial.update(status=done["status"], detail=done["detail"])
        return
    try:
        result = json.loads(done["output"])
        if "problem" in result:
            trial.update(status="failed", detail=experiment.clean(result["problem"], 300))
            return
        measure = result["measure"]
        if not isinstance(measure, dict) or measure.get("kind") != "trial":
            raise ValueError
        needed = ("units", "chance", "controls", "groups", "direction", "effect", "pairs")
        if any(key not in measure for key in needed):
            raise ValueError
        trial.update(status="observed", measure=measure)
    except (ValueError, KeyError, TypeError):
        trial.update(status="failed", detail="the interpreter's answer could not be read")


# ---- what the experiments change in the report ----------------------------------------------


def _comparison(trial: Row) -> tuple[str, str, str] | None:
    """The file, the options and the outcome that a per-block experiment compares."""
    steps = trial["spec"]["steps"]
    if steps[-1]["op"] != "compare":
        return None
    label = next(step for step in steps if step["op"] == "label")
    value = next(step for step in steps if step["op"] == "value")
    return str(label["file"]), str(label["column"]), str(value["column"])


def _place(measure: Row) -> tuple[str, str, str]:
    return str(measure["file"]), str(measure["by"]), str(measure["outcome"])


def _rests(analysis: Row, pick: Any, result: Row | None) -> list[Row]:
    """The comparisons the recommended approach rests on: all of them when the
    analysis lists them, and otherwise the one it summarises."""
    if pick is None:
        return []
    for way in analysis.get("alternatives") or []:
        if way.get("id") == pick and way.get("compared"):
            return list(way["compared"])
    return [result] if result is not None else []


def _subset(m: Row) -> bool:
    return m.get("kept") != m.get("rows")


def _agrees(trial: Row, said: Row, comparisons: list[Row]) -> bool:
    return said["state"] == "supported" and all(
        not _subset(m)
        and (
            str(trial["measure"]["direction"])[:NAME] == str(m["lowest"])[:NAME]
            or not m["apart"]
            or m.get("level")
        )
        for m in comparisons
    )


def _revise_ways(ways: list[Row], trials: list[Row], verdicts: list[Row]) -> None:
    """Evaluate every approach before describing which alternatives remain."""
    for trial, said in zip(trials, verdicts, strict=True):
        compared = _comparison(trial)
        if compared is None:
            continue
        unit = code(trial["spec"]["unit"])
        for way in ways:
            if way["status"] != "consistent":
                continue
            mine = [m for m in way.get("compared", []) if _place(m) == compared]
            if not mine or _agrees(trial, said, mine):
                continue
            way["status"] = "withdrawn"
            if any(_subset(m) for m in mine):
                reason = "Withheld: the experiment used all rows, not the matched subset."
            elif said["state"] == "not_run":
                reason = f"Withheld: the experiment counting each {unit} once was not run."
            else:
                reason = f"Withdrawn: counted once per {unit}, this did not hold up."
            way["evidence"] = f"{way.get('evidence', '')} {reason}".strip()


def revise(analysis: Row, trials: list[Row]) -> None:
    """Hold the analysis against the experiments, in place.

    A recommendation that rests on rows is kept only when the experiment that
    counted those rows properly agrees with it. Anything less withdraws it,
    and the report says what was believed and what changed. The experiments'
    own next steps and what they leave untested are added.
    """
    # Each verdict is worked out again from the experiment, its rule and its
    # numbers: what a record says the verdict was is not what this rests on.
    verdicts = [verdict(t["spec"], t["status"], t["measure"], t["detail"]) for t in trials]
    analysis["experiments"] = [
        {
            "id": trial["id"],
            "question": trial["spec"].get("question", ""),
            "state": said["state"],
            "text": said["text"],
            "next": said["next"],
        }
        for trial, said in zip(trials, verdicts, strict=True)
    ]
    if not trials:
        return
    advice = analysis["recommendation"]
    result = analysis.get("result")
    # Every comparison the recommended approach rests on. A verdict bears on
    # the advice only when its experiment compared one of these.
    rested = _rests(analysis, advice["alternative"], result)
    _revise_ways(analysis["alternatives"], trials, verdicts)
    tested: set[tuple[str, str, str]] = set()
    for trial, said in zip(trials, verdicts, strict=True):
        compared = _comparison(trial)
        unit = code(trial["spec"]["unit"])
        mine = [m for m in rested if compared == _place(m)]
        if compared is not None:
            tested.add(compared)
        if mine and advice["alternative"] is not None:
            if _agrees(trial, said, mine):
                advice["text"] += (
                    f" A generated experiment counted each {unit} once and agrees, per {unit}: "
                    f"{said['text']}"
                )
            else:
                before = advice["text"]
                ran = said["state"] != "not_run"
                found = mine[0]
                clear = found["apart"] and not found.get("level")
                rows = (
                    (
                        f"Row by row, {code(found['lowest'])} had the lower "
                        f"{code(found['outcome'])}, but every"
                        if clear
                        else f"Row by row the options could not be told apart by "
                        f"{code(found['outcome'])}, and every"
                    )
                    + f" row of one {unit} has the same option, so the rows are repeated "
                    f"samples and the {unit}s are what can be compared."
                )
                # Nothing is said to have been counted when nothing ran: the
                # recommendation is then withheld as a precaution, not refuted.
                why = (
                    f"The experiment {code(trial['id'])} counted each {unit} once, and that "
                    "recommendation does not stand"
                    if ran
                    else f"The experiment {code(trial['id'])}, which would count each {unit} "
                    "once, was not run, so that recommendation is withheld until it is. It is "
                    "not refuted"
                )
                if any(_subset(m) for m in mine):
                    rows = "The experiment on all rows cannot verify the matched subset."
                    why = "The matched subset needs its own experiment"
                kept = [
                    w
                    for w in analysis["alternatives"]
                    if w["status"] == "consistent" and w["id"] != advice["alternative"]
                ]
                still = (
                    " These alternatives remain consistent with their own evidence: "
                    + names([str(way["name"]) for way in kept])
                    + ". They have not been selected."
                    if kept
                    else ""
                )
                advice.update(
                    alternative=None,
                    text=f"No option can be preferred{'' if ran else ' yet'}. {rows} "
                    + ("" if ran else "The experiment that would compare them was not run. ")
                    + said["text"]
                    + still,
                )
                analysis["changed"].append(
                    {
                        "kind": "experiment",
                        "check": trial["id"],
                        "text": f"I had recommended: “{before}” {why}: {said['text']}",
                        "checks": [trial["id"]],
                    }
                )
                analysis["result"] = None
        elif (
            compared is not None
            and said["state"] == "supported"
            and advice["alternative"] is None
            and (not rested or mine)
        ):
            # The rows could not tell the options apart, and whole blocks can:
            # that is reported, and it is still not one of the plan's approaches.
            # An experiment on another comparison than the advice rested on
            # says nothing about it, and is left to its own entry.
            advice["text"] += (
                f" A generated experiment that counts each {unit} once does tell them apart: "
                f"{said['text']}"
            )
        if said["state"] == "not_run":
            analysis["unknowns"].append(
                f"The experiment {code(trial['id'])} was not run: {said['text']}"
            )
        else:
            analysis["unknowns"] += [
                f"Not tested by {code(trial['id'])}: {u}" for u in said["untested"]
            ]
    # Advice that rests on a comparison no experiment looked at is not backed
    # by the experiments on other comparisons, and the report says so.
    if tested and analysis["recommendation"]["alternative"] is not None:
        for m in rested:
            if _place(m) not in tested:
                analysis["unknowns"].append(
                    f"No experiment tested the comparison the recommendation rests on "
                    f"({code(m['by'])} by {code(m['outcome'])} in {code(m['file'])}): the "
                    "experiments above compared other columns, and say nothing about it."
                )
    # The next check is the first thing an experiment could not settle.
    order = ("control_failed", "inconclusive", "contradicted", "not_shown", "not_run", "supported")
    first = min(verdicts, key=lambda said: order.index(said["state"]))
    if first["state"] != "supported" or not analysis.get("next_check"):
        analysis["next_check"] = first["next"]
    else:
        analysis["next_check"] = f"{analysis['next_check']} Then: {first['next']}"
