"""An investigation drafted from the request itself, for any subject.

There is no kit for the subject here. The draft is made from three things and
nothing else: the sentences of the request, the passages a search of the
documents found (``research``), and what a first look says the sample's tables
hold (``tables.survey``). The words of the request choose the columns. No
subject is known in advance, and nothing in the draft says which answer is
right.

Three kinds of question can be drafted without knowing the subject:

- *What does each sentence rest on?* The passages and the columns that share
  its words, and the words that nothing in hand mentions.
- *Does the sample agree with a figure a document states?* A rate from a
  document is held against the rows of a table that counts time.
- *Can the rows tell the options apart?* Where the request names a column that
  holds a few options and a column of numbers to judge them by, three ways of
  finding out are compared, cheapest first: the rows as recorded, only the rows
  where everything else that was recorded matches, and a trial by the person.

What cannot be drafted this way is said in the plan, and ends up among the
unknowns.
"""

from __future__ import annotations

import re
from typing import Any

from forge.discovery import tables
from forge.discovery.words import terms

MAX_RATES = 3
MAX_OPEN = 4
SURVEY: dict[str, Any] = {
    "id": "survey",
    "question": "Which tables does the sample hold, and what is in each column?",
    "via": "",
    "tests": "readable",
    "probe": "table.survey",
    "args": {},
    "prediction": "At least one table can be read.",
    "expect": {"op": "some"},
    "needs": "",
    "deepen": False,
}


def _short(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _tables(surveyed: dict[str, Any] | None) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = (surveyed or {}).get("tables", [])
    return [t for t in found if not t["error"] and t["rows"]]


def coverage(
    asks: list[str], found: dict[str, Any] | None, surveyed: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """For each sentence of the request: the passages and columns that share
    its words, and the words that nothing in hand mentions."""
    passages = {a["ask"]: a for a in (found or {}).get("asks", [])}
    out = []
    for ask in asks:
        mine = terms(ask)
        fields: list[dict[str, str]] = []
        held: set[str] = set()
        for table in _tables(surveyed):
            name = set(terms(table["file"].rsplit(".", 1)[0])) & set(mine)
            if name:
                fields.append({"file": table["file"], "column": ""})
                held |= name
            for column in table["columns"]:
                shared = set(terms(column["name"] + " " + " ".join(column["values"]))) & set(mine)
                if shared:
                    fields.append({"file": table["file"], "column": column["name"]})
                    held |= shared
        mine_found = passages.get(ask, {"passages": [], "absent": list(mine.values())})
        absent = set(mine_found["absent"]) if found else set(mine.values())
        out.append(
            {
                "ask": ask,
                # Two shared words: the passage speaks to the sentence. One: it mentions it.
                "sources": [p for p in mine_found["passages"] if len(p["shared"]) > 1],
                "mentions": [p for p in mine_found["passages"] if len(p["shared"]) == 1],
                "fields": fields,
                "missing": sorted(
                    w for stem, w in mine.items() if w in absent and stem not in held
                ),
            }
        )
    return out


def _comparison(
    whole: set[str], objectives: set[str], surveyed: dict[str, Any] | None
) -> tuple[dict[str, str], str]:
    """The table, the column of options and the column to judge them by that
    the request's words name; or why there is none."""
    best: tuple[tuple[int, ...], dict[str, str]] | None = None
    half = ""
    for table in _tables(surveyed):
        options, outcomes = [], []
        for column in table["columns"]:
            named = len(set(terms(column["name"])) & whole)
            target = column["kind"] == "number" and bool(set(terms(column["name"])) & objectives)
            if (
                not target
                and 2 <= column["distinct"] <= tables.MAX_OPTIONS
                and not column["unique"]
            ):
                valued = len(set(terms(" ".join(column["values"]))) & whole)
                if named or valued:
                    # Of two columns the request names alike, the one with fewer
                    # values is the choice: the other more likely says which
                    # session or batch a row belongs to.
                    options.append(((named, valued, -column["distinct"]), column["name"]))
            # Prefer the measure explicitly requested over a grouping column.
            if column["kind"] == "number" and (
                target or not (column["rising"] and column["unique"])
            ):
                outcomes.append((named + int(target) * (len(whole) + 1), column["name"]))
        for score, by in sorted(options, key=lambda o: o[0], reverse=True)[:1]:
            judged = [(n, name) for n, name in outcomes if name != by]
            top = max(judged, key=lambda o: o[0], default=(0, ""))
            if top[0]:
                rank = (*score, top[0])
                if best is None or rank > best[0]:
                    best = (rank, {"file": table["file"], "by": by, "outcome": top[1]})
            elif not half:
                numbers = ", ".join(f"`{_short(name, 40)}`" for _, name in judged[:6]) or "none"
                half = (
                    f"The request names `{_short(by, 40)}` in {table['file']} as a choice, but no "
                    f"column of numbers to judge it by (columns of numbers there: {numbers}). "
                    "Say which one in the request, or in a plan."
                )[:480]
    if best:
        return best[1], ""
    if half:
        return {}, half
    if surveyed is None:
        return {}, "No sample was given, so there are no rows in which options could be compared."
    return {}, (
        "No column in the sample holds a few options that the request asks about, so nothing "
        "could be compared."
    )


def _clock(figure: dict[str, Any], surveyed: dict[str, Any] | None) -> dict[str, str] | None:
    """The table this figure is about, and its column that counts time."""
    about = set(figure["about"])
    best: tuple[int, dict[str, str]] | None = None
    for table in _tables(surveyed):
        words = set(terms(table["file"].rsplit(".", 1)[0]))
        for column in table["columns"]:
            words |= set(terms(column["name"]))
        clocks = [c for c in table["columns"] if c["kind"] == "number" and c["rising"]]
        clocks.sort(key=lambda c: not c["unit"])
        shared = len(words & about)
        if shared and clocks and (best is None or shared > best[0]):
            best = (shared, {"file": table["file"], "column": clocks[0]["name"]})
    return best[1] if best else None


def from_goal(
    problem: str,
    asks: list[str],
    found: dict[str, Any] | None,
    surveyed: dict[str, Any] | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The plan, and what each sentence of the request rests on."""
    covered = coverage(asks, found, surveyed)
    whole = {stem for ask in asks for stem in terms(ask)}
    plan: dict[str, Any] = {
        "problem": problem,
        "scope": "",
        "decisions": [],
        "assumptions": [],
        "alternatives": [],
        "only_one_reason": "",
        "no_alternative_reason": "",
        "sources": [],
        "checks": [],
    }
    scope = []
    if surveyed is not None:
        plan["assumptions"].append(
            {
                "id": "readable",
                "belief": "The sample holds at least one table that can be read.",
                "disproved_by": "No file in it is a table with a header row.",
                "if_false": "Export the records as a table (CSV), or write a plan for another "
                "kind of look.",
            }
        )
        plan["checks"].append(dict(SURVEY))

    # ---- a figure from a document, held against the rows --------------------------
    figures = (found or {}).get("figures", [])
    timed = [(f, _clock(f, surveyed)) for f in figures]
    timed.sort(key=lambda pair: pair[1] is None)
    done: set[tuple[str, float]] = set()
    sources: dict[str, str] = {}
    for figure, clock in timed:
        key = (figure["doc"], figure["per_second"])
        if key in done or len(done) >= MAX_RATES or (surveyed is not None and clock is None):
            continue
        done.add(key)
        number = len(done)
        if figure["doc"] not in sources:
            sources[figure["doc"]] = f"s{len(sources) + 1}"
            plan["sources"].append(
                {
                    "id": sources[figure["doc"]],
                    "file": figure["doc"],
                    "title": figure["title"],
                    "url": figure["url"],
                    "retrieved": figure["retrieved"],
                }
            )
        rate = f"{figure['per_second']:g} per second"
        plan["assumptions"].append(
            {
                "id": f"stated-rate-{number}",
                "belief": f"What {figure['doc']} states holds here: {rate}.",
                "disproved_by": "The rows of the sample are not about that far apart in time.",
                "if_false": "Go by the rate the sample shows, and find out why the document "
                "differs (another setting, another version, another source).",
                "cites": sources[figure["doc"]],
                "quote": figure["quote"],
            }
        )
        check: dict[str, Any] = {
            "id": f"rate-{number}",
            "question": f"Are the rows about as far apart in time as {figure['doc']} states?",
            "tests": f"stated-rate-{number}",
            "prediction": f"About {rate}.",
            "expect": {"op": "about", "value": figure["per_second"]},
        }
        if clock:
            check.update(probe="table.rate", args=clock)
        else:
            check.update(
                probe="",
                needs="Bring a sample of the records as a table with a column that counts time "
                "(no credentials, no private content), and run this again with --sample.",
            )
        plan["checks"].append(check)
    if done:
        plan["decisions"].append(
            {
                "id": "how-often",
                "question": "How often does a new record arrive, and can the figure in the "
                "documents be relied on?",
            }
        )
        scope.append("whether the sample agrees with the rates the documents state")

    # ---- the options in the rows -----------------------------------------------------
    objectives = {
        word
        for ask in asks
        for match in re.finditer(
            r"\b(?:lower|higher|fewer|less|greater|reduce|minimi[sz]e|maximi[sz]e)\s+(?:the\s+)?([\w-]+)",
            ask,
            re.I,
        )
        for word in terms(match[1])
    }
    chosen, why_not = _comparison(whole, objectives, surveyed)
    if chosen:
        by, outcome = _short(chosen["by"]), _short(chosen["outcome"])
        least = tables.MIN_ROWS
        plan["decisions"].append(
            {
                "id": "which-option",
                "question": f"Can the rows in {chosen['file']} show which option of `{by}` goes "
                f"with a lower or a higher `{outcome}`?",
            }
        )
        scope.append(f"whether the recorded rows can tell the options of `{by}` apart")
        plan["alternatives"] = [
            {
                "id": "as-recorded",
                "name": "Compare the options on the rows as they were recorded",
                "why": "It uses every row and asks for nothing new.",
                "drawback": "Anything else that changed along with the option is counted as the "
                "option's doing.",
            },
            {
                "id": "matched-rows",
                "name": "Compare only the rows where everything else that was recorded matches",
                "why": "It takes out the differences that were written down.",
                "drawback": "Fewer rows are left, and nothing can be done about what was not "
                "recorded.",
            },
            {
                "id": "trial",
                "name": "Run a trial: every option under the same conditions",
                "why": "It is the only one of the three that tests the option and nothing else.",
                "drawback": "It takes the person's time, and one trial is still one trial.",
            },
        ]
        plan["assumptions"] += [
            {
                "id": "same-conditions",
                "belief": f"Nothing else that was recorded differs between the options of `{by}`.",
                "disproved_by": "Another column takes different values for different options.",
                "if_false": "The rows as recorded cannot say which option is better: compare "
                "matched rows, or run a trial.",
            },
            {
                "id": "enough-overlap",
                "belief": "Enough rows remain where everything else that was recorded matches.",
                "disproved_by": f"Fewer than {least} rows for an option remain, or they still "
                "differ in something else.",
                "if_false": "These rows cannot tell the options apart: only a trial can.",
            },
        ]
        asked = {"file": chosen["file"], "outcome": chosen["outcome"], "by": chosen["by"]}
        plan["checks"] += [
            {
                "id": "recorded",
                "question": f"On all rows: how does `{outcome}` differ between the options, and "
                "does anything else differ with them?",
                "via": "as-recorded",
                "tests": "same-conditions",
                "probe": "table.compare",
                "args": {**asked, "matched": 0},
                "prediction": f"No other column differs, and each option has at least {least} "
                "rows.",
                "expect": {"op": "balanced"},
            },
            {
                "id": "matched",
                "question": f"On the rows where the other columns match: how does `{outcome}` "
                "differ between the options?",
                "via": "matched-rows",
                "tests": "enough-overlap",
                "probe": "table.compare",
                "args": {**asked, "matched": 1},
                "prediction": f"At least {least} matching rows remain for each option.",
                "expect": {"op": "balanced"},
            },
            {
                "id": "trial-run",
                "question": "Does the option that looked better still look better when nothing "
                "else changes?",
                "via": "trial",
                "probe": "",
                "needs": f"Record at least {least} rows for each option of `{by}` with "
                "everything else held the same, add them to the sample and run this again.",
                "prediction": "The same option comes out ahead.",
                "expect": {"op": "some"},
            },
        ]
    else:
        plan["no_alternative_reason"] = why_not

    # ---- what nothing in hand speaks to -----------------------------------------------
    bare = [c["ask"] for c in covered if not c["sources"] and not c["fields"]]
    for number, ask in enumerate(bare[:MAX_OPEN], 1):
        plan["decisions"].append(
            {
                "id": f"evidence-{number}",
                "question": f"What would show whether this can be done: “{_short(ask, 200)}”?",
            }
        )
    plan["scope"] = "; ".join(scope)[:480]
    return plan, covered
