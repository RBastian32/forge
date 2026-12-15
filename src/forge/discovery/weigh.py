"""From measurements and documents to conclusions, for any subject.

This is ``compare`` for plans whose checks measure tables (or run nothing at
all). The rules are about evidence and know no subject:

- A prediction is *held*, *contradicted* or *inconclusive*. Too few rows, a
  column without a unit, a look that could not be taken: all inconclusive.
  That is a result, and it is called no evidence.
- An approach is *ruled out* when a check that looks through it contradicts
  its prediction, *incomplete* when such a check is inconclusive, *untested*
  when nothing was observed. The recommendation is the first listed approach
  that is none of these. When there is none, the analysis says so and names
  the next check.
- Five kinds of statement are kept apart: what a *source* says (a quote from a
  document, with where it was found), what was *observed* (a probe returned
  it), what is *inferred* from observations, what was *blocked* or *failed*,
  and what is *unverified*. A source never counts as an observation, and a
  citation whose quote was not found in the copy is said to be unchecked.
- A difference between options is an association in the rows that were
  recorded. Nothing here says that an option causes it.

Everything is computed from the plan, the checks, the rows and the recorded
context (what the search found, what each sentence rests on, which quotes were
found), so a saved record can be analysed again and must give the same.
"""

from __future__ import annotations

import math
from typing import Any

from forge.discovery import research
from forge.discovery.compare import code, count, names, safe, scope_line

Row = dict[str, Any]
TOLERANCE = 0.1
# Rows have one rate only when most of the steps between them are alike.
STEADY = 0.5
MAX_SOURCES = 8
ONE_SAMPLE = "This is one sample: other rows may behave differently."
ONLY_RECORDED = (
    "Only what was recorded can be compared: something that changed and was not written down "
    "does not show here."
)
NO_REASON = "So these rows give no reason to prefer an option."
ASSOCIATION = (
    "This is an association in one sample, not a test of the option: something that was not "
    "recorded may differ too. Confirm it with a trial before relying on it."
)


def _measure(row: Row | None, kind: str = "") -> Row | None:
    found: Row | None = (row or {}).get("measure") if row and row["status"] == "observed" else None
    return found if found and (not kind or found.get("kind") == kind) else None


def _steady(measure: Row) -> bool:
    return measure["regular"] is not None and measure["regular"] > STEADY


def _few(measure: Row) -> str:
    rows = " and ".join(str(g["rows"]) for g in measure["groups"])
    return f"too few rows ({rows}, where at least {measure['min_rows']} for each option are needed)"


def _differs(measure: Row) -> str:
    return "; ".join(
        f"{code(c['column'])} differs: {safe(c['how'])}"
        for c in measure["conditions"]
        if c["differs"]
    )


def _said(row: Row) -> str:
    """What a look showed, in a few words, for the sentence that reports it."""
    measure = _measure(row)
    if measure is None:
        return safe(row["detail"])
    if measure["kind"] == "rate":
        if measure["step"] is None:
            return f"too few rows in {code(measure['file'])} to say how far apart they are"
        if measure["per_second"] is None:
            return (
                f"a row every {measure['step']:g} in {code(measure['file'])}, and "
                f"{code(measure['column'])} has no unit of time"
            )
        if not _steady(measure):
            return (
                f"the rows in {code(measure['file'])} are not evenly spaced (only "
                f"{measure['regular']:.0%} of the steps are near the usual one), so no one rate "
                "describes them"
            )
        return f"about {measure['per_second']:.3g} per second in {code(measure['file'])}"
    if measure["kind"] == "compare":
        if not measure["enough"]:
            return _few(measure)
        return _differs(measure) or "nothing else that was recorded differs"
    return safe(row["note"])


def _judge(checks: list[Row], by: dict[str, Row]) -> dict[str, str]:
    outcome: dict[str, str] = {}
    for check in checks:
        expect, row = check.get("expect"), by.get(check["id"])
        if not expect or row is None:
            continue
        measure = _measure(row)
        held: bool | None = None
        if measure is None:
            pass
        elif expect["op"] == "some":
            if measure["kind"] == "survey":
                held = any(not t["error"] and t["rows"] for t in measure["tables"])
            elif measure["kind"] == "rate":
                held = measure["step"] is not None
            else:
                held = measure["kept"] > 0
        elif expect["op"] == "balanced" and measure["kind"] == "compare":
            if measure["enough"]:
                held = not measure["differing"]
        elif expect["op"] == "about" and measure["kind"] == "rate":
            rate, wanted = measure["per_second"], expect.get("value")
            if rate is not None and wanted and _steady(measure):
                held = abs(rate - wanted) <= TOLERANCE * wanted
        outcome[check["id"]] = (
            "inconclusive" if held is None else "held" if held else "contradicted"
        )
    return outcome


def _line(measure: Row) -> str:
    """The comparison in one sentence: which option is lower, and how clearly."""
    low = next(g for g in measure["groups"] if g["name"] == measure["lowest"])
    high = next(g for g in measure["groups"] if g["name"] == measure["highest"])
    if measure.get("level"):
        rows = " and ".join(str(g["rows"]) for g in measure["groups"])
        text = (
            f"the options have the same median {code(measure['outcome'])} ({low['median']:g}; "
            f"{rows} rows), so none of them is ahead"
        )
        return f"{text}, with {_few(measure)}" if not measure["enough"] else text
    text = (
        f"{code(low['name'])} has the lower {code(measure['outcome'])} and {code(high['name'])} "
        f"the higher (medians {low['median']:g} and {high['median']:g}; {low['rows']} and "
        f"{high['rows']} rows)"
    )
    pairs = f"{measure['pairs_lower']} of {measure['pairs']} pairings"
    if len(measure["groups"]) > 2:
        pairs += f" with {code(measure['nearest'])}, the option nearest to it"
    if not measure["enough"]:
        return f"{text}, with {_few(measure)}"
    if measure["apart"]:
        return f"{text}: it is lower in {pairs}"
    return f"{text}, but there is no clear difference: it is lower in only {pairs}"


def _split(compared: list[Row]) -> bool:
    """Whether two comparisons of the same thing name different options, or one
    is clear and the other is not."""
    seen: dict[tuple[str, str], set[str]] = {}
    for measure in compared:
        ahead = measure["lowest"] if measure["apart"] and not measure.get("level") else ""
        seen.setdefault((measure["outcome"], measure["by"]), set()).add(ahead)
    return any(len(found) > 1 for found in seen.values())


def _ways(plan: Row, checks: list[Row], by: dict[str, Row], outcome: dict[str, str]) -> list[Row]:
    ways: list[Row] = []
    for alt in plan["alternatives"]:
        mine = [c for c in checks if c["via"] == alt["id"] and c["id"] in by]
        looks = [by[c["id"]] for c in mine]
        observed = [r for r in looks if r["status"] == "observed"]
        results = [outcome.get(r["check"], "") for r in observed]
        compared = [m for r in observed if (m := _measure(r, "compare"))]
        # Whatever a check predicted, a comparison stands only when it has
        # enough rows and nothing else differs, and an approach holds only
        # when every look through it gave a result.
        if not observed:
            status = "untested"
        elif "contradicted" in results or any(m["enough"] and m["differing"] for m in compared):
            status = "ruled_out"
        elif (
            "inconclusive" in results
            or len(observed) < len(looks)
            or any(not m["enough"] for m in compared)
            or _split(compared)
        ):
            status = "incomplete"
        else:
            status = "consistent"
        not_seen = [
            f"{r['check']}: {r['status'].replace('_', ' ')}, {r['detail']}"
            for r in looks
            if r["status"] != "observed"
        ]
        if not observed:
            evidence = "No observation. " + "; ".join(safe(text) for text in not_seen)
        elif compared:
            last = next((m for m in reversed(compared) if m["differing"]), compared[-1])
            evidence = f"{_line(last)[0].upper()}{_line(last)[1:]}. "
            if status == "ruled_out":
                evidence += f"But {_differs(last)}."
            elif last["matched_on"]:
                evidence += (
                    f"Only the {last['kept']} of {last['rows']} rows where "
                    f"{names(last['matched_on'])} match."
                )
            elif status == "consistent":
                evidence += "Nothing else that was recorded differs."
        else:
            evidence = "; ".join(f"{code(r['check'])}: {_said(r)}" for r in observed)
        if status == "incomplete" and _split(compared):
            evidence = (
                "Its comparisons disagree: "
                + "; ".join(f"in {code(m['file'])} {_line(m)}" for m in compared)
                + "."
            )
        if observed and not_seen:
            evidence = f"{evidence.rstrip()} No result from " + "; ".join(
                safe(text).rstrip(".") for text in not_seen
            )
            evidence += "."
        ways.append(
            {
                "id": alt["id"],
                "name": alt["name"],
                "checks": [r["check"] for r in looks],
                "observed": [r["check"] for r in observed],
                "finished": bool(observed),
                "not_seen": not_seen,
                "seen": [],
                "missing": [],
                "conflicts": [],
                "status": status,
                "evidence": evidence,
                # Every comparison this approach rests on, not only the last:
                # an experiment on any of them bears on the approach.
                "compared": [
                    {
                        k: m.get(k)
                        for k in (
                            "file",
                            "by",
                            "outcome",
                            "lowest",
                            "apart",
                            "level",
                            "rows",
                            "kept",
                        )
                    }
                    for m in compared
                ],
            }
        )
    return ways


def _result(way: Row | None, by: dict[str, Row]) -> Row | None:
    """The comparison the recommended approach rests on."""
    if way is None:
        return None
    found = [m for c in way["observed"] if (m := _measure(by[c], "compare"))]
    if not found:
        return None
    keep = ("file", "outcome", "by", "rows", "kept", "matched_on", "groups", "lowest", "highest")
    return {
        **{k: found[-1][k] for k in keep},
        **{k: found[-1][k] for k in ("apart", "pairs", "pairs_lower")},
    }


def _advice(
    plan: Row, ways: list[Row], by: dict[str, Row], any_seen: bool
) -> tuple[Row, Row | None]:
    pick = next((w for w in ways if w["status"] == "consistent"), None)
    result = _result(pick, by)
    tested = [w for w in ways if w["observed"]]
    rests = [c for w in tested for c in w["observed"]]
    if pick is not None:
        if result is None:
            text = f"{safe(pick['name'])}. Its checks held on this sample."
        else:
            found = [m for c in pick["observed"] if (m := _measure(by[c], "compare"))][-1]
            line = _line(found)
            text = f"{safe(pick['name'])}. In these rows {line}. "
            if found["matched_on"]:
                text += (
                    f"Only the {found['kept']} of {found['rows']} rows where "
                    f"{names(found['matched_on'])} match were compared. "
                )
            else:
                text += "Nothing else that was recorded differs between the options. "
            text += NO_REASON if found.get("level") or not found["apart"] else ASSOCIATION
        return (
            {
                "alternative": pick["id"],
                "text": text,
                "cross_checked": False,
                "checks": pick["observed"],
            },
            result,
        )
    if not ways:
        why = safe(plan.get("no_alternative_reason") or "Nothing was compared.", 500)
        text = f"No recommendation: {why[0].lower()}{why[1:]}"
        if not any_seen:
            text = "No recommendation: nothing was observed, so every claim here is unverified."
    elif not tested:
        text = "No recommendation: nothing was observed, so every claim here is unverified."
    else:
        few = [
            m
            for w in tested
            for c in w["observed"]
            if (m := _measure(by[c], "compare")) and not m["enough"]
        ]
        ruled = [w for w in ways if w["status"] == "ruled_out"]
        if few and not ruled:
            text = f"No option can be preferred yet: {_few(few[0])}."
        else:
            parts = []
            for way in ruled:
                seen = [m for c in way["observed"] if (m := _measure(by[c], "compare"))]
                if seen and seen[-1]["differing"]:
                    parts.append(_differs(seen[-1]))
            for way in ways:
                if way["status"] == "untested" and way["not_seen"] and way["checks"]:
                    row = by[way["checks"][0]]
                    if row["status"] == "blocked":
                        parts.append(safe(row["detail"]))
            why = "; ".join(dict.fromkeys(parts)) or "no approach held on this sample"
            text = (
                f"No option can be preferred from these rows: {why}. Only a comparison under the "
                "same conditions can tell them apart."
            )
    return {"alternative": None, "text": text, "cross_checked": False, "checks": rests}, None


def _source(belief: Row, plan: Row, citations: Row, checks: list[Row]) -> Row | None:
    if not belief.get("cites"):
        return None
    listed: list[Row] = plan.get("sources", [])
    about: Row = next((s for s in listed if s["id"] == belief["cites"]), {})
    found = citations.get(belief["id"], {})
    # The document is given the verdict of a check only when the quote was
    # found in the copy and the sentence it stands in states the very figure
    # the check tested: read whole, with whatever denies or limits it, and
    # with no tolerance of its own.
    tested = [
        c["expect"].get("value")
        for c in checks
        if c["tests"] == belief["id"] and c.get("expect") and c["expect"]["op"] == "about"
    ]
    said = [f["per_second"] for f in research.figures(str(found.get("context", "")))]
    backs = (
        bool(found.get("checked"))
        and bool(tested)
        and all(
            value and any(math.isclose(value, one, rel_tol=1e-6) for one in said)
            for value in tested
        )
    )
    return {
        "backs": backs,
        "id": belief["cites"],
        "doc": about.get("file", ""),
        "title": about.get("title", ""),
        "url": about.get("url", ""),
        "retrieved": about.get("retrieved", ""),
        "quote": belief.get("quote", ""),
        "checked": bool(found.get("checked")),
        "line": int(found.get("line", 0)),
        "why": found.get("why", "no copy of the document was given (--docs)"),
    }


def _apart(source: Row) -> str:
    """Why a verdict on the plan's prediction is not a verdict on the document."""
    name = code(source["doc"] or source["id"])
    if not source["checked"]:
        return (
            f"The quote the plan gives from {name} was not checked ({safe(source['why'])}), so "
            "this is no verdict on that document."
        )
    return (
        f"The quote from {name} does not state the figure that was tested, so this is no "
        "verdict on that document."
    )


def _changed(
    plan: Row,
    checks: list[Row],
    by: dict[str, Row],
    ways: list[Row],
    beliefs: dict[str, Row],
    outcome: dict[str, str],
    pick: str | None,
) -> list[Row]:
    changed: list[Row] = []
    for check in checks:
        row = by.get(check["id"])
        if row is None or outcome.get(check["id"]) != "contradicted":
            continue
        belief = beliefs.get(check["tests"])
        if belief and belief["source"] and belief["source"]["backs"]:
            source = belief["source"]
            text = (
                f"{code(source['doc'] or source['id'])} says: “{safe(source['quote'])}” "
                f"{code(check['id'])} showed otherwise ({_said(row)}). {safe(belief['if_false'])}"
            )
        elif belief:
            text = (
                f"I assumed: “{safe(belief['belief'])}” {code(check['id'])} showed otherwise "
                f"({_said(row)}). {safe(belief['if_false'])}"
            )
            if belief["source"]:
                text += f" {_apart(belief['source'])}"
        else:
            text = (
                f"I predicted: “{safe(check['prediction'])}” {code(check['id'])} showed "
                f"otherwise ({_said(row)})."
            )
        changed.append(
            {"kind": "prediction", "check": check["id"], "text": text, "checks": [check["id"]]}
        )
    lead = ways[0] if ways else None
    if lead is None or lead["id"] == pick or not any(w["observed"] for w in ways):
        return changed
    way_of = {w["id"]: w for w in ways}
    if lead["status"] == "ruled_out":
        seen = [m for c in lead["observed"] if (m := _measure(by[c], "compare"))]
        why = (
            f"It is ruled out: {_differs(seen[-1])}."
            if seen and seen[-1]["differing"]
            else ("A check that looks through it contradicted its prediction.")
        )
    elif lead["status"] == "untested":
        why = "It could not be observed here."
    else:
        why = "It gave no evidence either way."
    now = (
        f"The recommendation is now “{safe(way_of[pick]['name'])}”."
        if pick
        else "Nothing replaces it yet."
    )
    text = f"I started from “{safe(lead['name'])}”, listed first as the cheapest. {why} {now}"
    rests = list(dict.fromkeys([*lead["checks"], *(way_of[pick]["observed"] if pick else [])]))
    changed.append({"kind": "course", "check": "", "text": text, "checks": rests})
    return changed


def _passage(passage: Row) -> Row:
    keep = ("doc", "line", "quote", "title", "url", "retrieved")
    return {
        **{k: passage.get(k, "") for k in keep},
        "says": passage.get("says", "claim"),
        "checked": True,
    }


def _findings(
    checks: list[Row],
    rows: list[Row],
    ways: list[Row],
    beliefs: list[Row],
    outcome: dict[str, str],
    context: Row,
) -> list[Row]:
    findings: list[Row] = []
    by = {row["check"]: row for row in rows}

    def found(kind: str, text: str, rests: list[str], source: Row | None = None) -> None:
        entry: Row = {"kind": kind, "text": text, "checks": list(dict.fromkeys(rests))}
        if source is not None:
            entry["source"] = source
        findings.append(entry)

    # What the documents say. Each is a quote that the search found in the copy.
    quoted: dict[tuple[str, int, str], Row] = {}
    for ask in context.get("asks") or []:
        for passage in ask["sources"]:
            quoted.setdefault((passage["doc"], passage["line"], passage["quote"]), passage)
    research = context.get("research") or {}
    for figure in research.get("figures", []):
        quoted.setdefault((figure["doc"], figure["line"], figure["quote"]), figure)
    for passage in list(quoted.values())[:MAX_SOURCES]:
        where = f"{code(passage['doc'])}, line {passage['line']}"
        # A measurement the document reports is its author's: still a statement
        # of the document, and never something that was seen here.
        verb = "says, as its own measurement" if passage.get("says") == "measurement" else "says"
        found("source", f"{where} {verb}: “{safe(passage['quote'], 400)}”", [], _passage(passage))
    for clash in research.get("conflicts", []):
        said = "; ".join(
            f"{code(f['doc'])} says {f['per_second']:g} per second (“{safe(f['text'])}”)"
            for f in clash["figures"]
        )
        if clash.get("like", True):
            text = f"The documents disagree about “{safe(clash['about'])}”: {said}."
        else:
            # Different figures for different things contradict nothing.
            text = (
                f"The documents give different figures for “{safe(clash['about'])}”, and they "
                f"may not be the same quantity ({safe(clash['unlike'])}): {said}."
            )
        found("source", text, [], _passage(clash["figures"][0]))

    for row in rows:
        name, here = code(row["check"]), [row["check"]]
        measure = _measure(row)
        if measure is None and row["status"] == "observed":
            found("observed", f"{name}: {safe(row['note'])}.", here)
        elif measure is None:
            kind = {"blocked": "blocked", "not_run": "unverified"}.get(row["status"], "failed")
            verb = {
                "blocked": "could not look",
                "not_run": "was not run",
            }.get(row["status"], "gave no result")
            found(kind, f"{name} {verb}: {safe(row['detail']).rstrip('.')}.", here)
        elif measure["kind"] == "survey":
            good = [t for t in measure["tables"] if not t["error"]]
            said = "; ".join(
                f"{code(t['file'])} ({count(t['rows'], 'row')}: "
                f"{names([c['name'] for c in t['columns']], 8)})"
                for t in good[:6]
            )
            found(
                "observed",
                f"{name} read {count(len(good), 'table')}" + (f": {said}." if said else "."),
                here,
            )
        elif measure["kind"] == "rate":
            text = (
                f"{name} timed {code(measure['file'])} by {code(measure['column'])}: {_said(row)}"
            )
            if measure["regular"] is not None:
                alike = f"{measure['regular']:.0%} of the steps alike"
                text += f" ({count(measure['rows'], 'row')}, {alike})"
            found("observed", text + ".", here)
        else:
            text = (
                f"{name} compared {code(measure['outcome'])} between the options of "
                f"{code(measure['by'])} on {measure['kept']} of {count(measure['rows'], 'row')}"
            )
            if measure["matched_on"]:
                text += f" (those where {names(measure['matched_on'])} match)"
            text += f": {_line(measure)}. "
            text += (
                f"{_differs(measure)}."
                if measure["differing"]
                else ("Nothing else that was recorded differs between them.")
            )
            found("observed", text, here)

    for belief in beliefs:
        source = belief["source"]
        if not source or belief["status"] == "unverified":
            continue
        looked = [by[c] for c in belief["checks"] if c in by and _measure(by[c])]
        if not looked:
            continue
        verb = "holds for" if belief["status"] == "supported" else "does not hold for"
        if source["backs"]:
            text = (
                f"What {code(source['doc'] or source['id'])} says {verb} this sample: "
                f"{_said(looked[0])}."
            )
        else:
            text = (
                f"The plan's prediction (“{safe(belief['belief'])}”) {verb} this sample: "
                f"{_said(looked[0])}. {_apart(source)}"
            )
        found("inferred", text, belief["checks"])
    for way in ways:
        if way["status"] == "ruled_out":
            text = f"“{safe(way['name'])}” cannot tell the options apart here. {way['evidence']}"
            found("inferred", text, way["observed"])
    return findings


def _unknowns(
    plan: Row,
    checks: list[Row],
    by: dict[str, Row],
    ways: list[Row],
    beliefs: list[Row],
    context: Row,
) -> list[str]:
    unknowns = [scope_line(plan)] if plan.get("scope") else []
    if not plan["alternatives"] and plan.get("no_alternative_reason"):
        unknowns.append(safe(plan["no_alternative_reason"], 500))
    asks = context.get("asks") or []
    for ask in asks:
        if not ask["sources"] and not ask["fields"]:
            unknowns.append(
                f"Nothing in hand speaks to: “{safe(ask['ask'])}” (no passage in the documents, no "
                "column in the sample)."
            )
    absent = list(dict.fromkeys(word for ask in asks for word in ask["missing"]))
    if absent and (context.get("research") or any(a["fields"] for a in asks)):
        unknowns.append(
            "Words of the request that no document and no column mentions: "
            + ", ".join(safe(word, 40) for word in absent[:20])
            + (f" and {len(absent) - 20} more" if len(absent) > 20 else "")
            + ". What they ask for has no source here."
        )
    for check in checks:
        row = by.get(check["id"])
        if row is not None and row["status"] == "not_run":
            unknowns.append(
                f"{code(check['id'])} was not run ({safe(row['detail'])}): "
                f"{safe(check['question'])}"
            )
    for way in ways:
        if way["status"] == "untested":
            if way["checks"] and all(by[c]["status"] == "not_run" for c in way["checks"]):
                continue  # said just above, check by check
            why = "; ".join(safe(text) for text in way["not_seen"]) or "no check ran"
            unknowns.append(f"“{safe(way['name'])}” was not tested ({why.rstrip('.')}).")
        elif way["status"] == "incomplete":
            unknowns.append(f"“{safe(way['name'])}” gave no evidence either way: {way['evidence']}")
    for belief in beliefs:
        if belief["status"] != "unverified":
            continue
        row = next((by[c] for c in belief["checks"] if c in by and _measure(by[c])), None)
        why = f" ({_said(row)})" if row is not None else ""
        unknowns.append(f"Unverified: {safe(belief['belief'])}{why}")
        if belief["source"] and not belief["source"]["checked"]:
            unknowns.append(
                f"The quote from {code(belief['source']['doc'] or belief['source']['id'])} is "
                f"cited, not checked: {safe(belief['source']['why'])}."
            )
    research = context.get("research") or {}
    # A figure is checked when a check was drafted for that document and that
    # value, whichever of the document's sentences was quoted for it.
    value_of = {c["tests"]: c["expect"].get("value") for c in checks if c.get("expect")}
    checked = {(b["source"]["doc"], value_of.get(b["id"])) for b in beliefs if b["source"]}
    loose: dict[tuple[str, float], Row] = {}
    for figure in research.get("figures", []):
        key = (figure["doc"], figure["per_second"])
        if key not in checked:
            loose.setdefault(key, figure)
    for figure in list(loose.values())[:4]:
        unknowns.append(
            f"Stated and not checked here: {code(figure['doc'])} gives “{safe(figure['text'])}” "
            "for something no table in the sample could be timed against."
        )
    used = {p["doc"] for ask in asks for p in [*ask["sources"], *ask["mentions"]]}
    used |= {f["doc"] for f in research.get("figures", [])}
    for doc in research.get("docs", []):
        if doc["file"] in used and not doc["url"]:
            unknowns.append(
                f"{code(doc['file'])} carries no address or date: it is quoted as a note, not as "
                "documentation."
            )
    seen = [m for row in by.values() if (m := _measure(row))]
    for measure in seen:
        if measure["kind"] != "survey":
            continue
        for table in measure["tables"]:
            if table["error"]:
                unknowns.append(f"{code(table['file'])} was not read: {safe(table['error'])}.")
        if measure["other"]:
            unknowns.append(f"Not read, because not a table: {names(measure['other'])}.")
    if seen:
        unknowns.append(ONE_SAMPLE)
    if any(m["kind"] == "compare" for m in seen):
        unknowns.append(ONLY_RECORDED)
    return unknowns


def _next(
    checks: list[Row], rows: list[Row], by: dict[str, Row], pick: str | None, context: Row
) -> str:
    people = [c for c in checks if not c["probe"] and c.get("needs")]
    trial = next((c for c in people if c["via"] and c["via"] != pick), None)
    if trial:
        text = f"Ask the person: {safe(trial['needs'], 400)}"
        differing = [
            col for row in rows if (m := _measure(row, "compare")) for col in m["differing"]
        ]
        if differing:
            text += f" Keep {names(list(dict.fromkeys(differing)))} the same for every option."
        return text
    if people:
        return f"Ask the person: {safe(people[0]['needs'], 400)}"
    if any(r["status"] == "not_run" for r in rows):
        return "Run again with a higher limit (--max-checks), so that every check runs."
    if not any(_measure(row) for row in rows):
        return (
            "Bring a disposable sample of the records as tables (CSV), with no credentials or "
            "private content, and run this again with --sample."
        )
    bare = [a["ask"] for a in context.get("asks") or [] if not a["sources"] and not a["fields"]]
    if bare:
        return (
            f"Find a document or a record that speaks to “{safe(bare[0])}”, add it to the "
            "documents or the sample, and run this again."
        )
    absent = list(
        dict.fromkeys(word for ask in context.get("asks") or [] for word in ask["missing"])
    )
    if absent:
        # Something the request names has no source in hand: that comes first.
        words = ", ".join(safe(word, 40) for word in absent[:8])
        return (
            f"Nothing in hand mentions: {words}. Find a document or a record that does, add it to "
            "the documents or the sample, and run this again."
        )
    return "Repeat these checks on a second sample before building. Stop if a result changes."


def analyse(plan: Row, checks: list[Row], rows: list[Row], context: Row | None = None) -> Row:
    """Everything the report says, from the plan, the observations and the context."""
    context = context or {}
    by = {row["check"]: row for row in rows}
    outcome = _judge(checks, by)
    ways = _ways(plan, checks, by, outcome)
    citations = context.get("citations") or {}
    beliefs: list[Row] = []
    for belief in plan["assumptions"]:
        tested = [c["id"] for c in checks if c["tests"] == belief["id"]]
        results = [outcome.get(c, "inconclusive") for c in tested]
        status = (
            "refuted"
            if "contradicted" in results
            else "supported"
            if results and all(r == "held" for r in results)
            else "unverified"
        )
        beliefs.append(
            {
                **belief,
                "status": status,
                "checks": tested,
                "source": _source(belief, plan, citations, checks),
            }
        )
    any_seen = any(_measure(row) for row in rows)
    advice, result = _advice(plan, ways, by, any_seen)
    analysis = {
        "kind": "measure",
        "known": [],
        "alternatives": ways,
        "assumptions": beliefs,
        "expectations": outcome,
        "recommendation": advice,
        "result": result,
        "changed": _changed(
            plan, checks, by, ways, {b["id"]: b for b in beliefs}, outcome, advice["alternative"]
        ),
        "findings": _findings(checks, rows, ways, beliefs, outcome, context),
        "conflicts": [],
        "unknowns": _unknowns(plan, checks, by, ways, beliefs, context),
        "next_check": _next(checks, rows, by, advice["alternative"], context),
        "experiments": [],
    }
    if context.get("experiments"):
        # What the generated experiments found is held against all of the above.
        from forge.discovery import lab

        lab.revise(analysis, context["experiments"])
    if context.get("iteration"):
        # And then against the follow-up rounds, when iteration was asked for.
        from forge.discovery import iterate

        iterate.apply(
            analysis, checks, rows, context.get("experiments") or [], context["iteration"]
        )
    return analysis
