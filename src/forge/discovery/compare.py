"""From observations to conclusions: compare, recommend, say what is not known.

Nothing here knows which approach should win. Every alternative is held
against what any observed look found: one that lacks an item another look saw
is ruled out, with the check that saw it. The recommendation is the first
listed alternative (they are listed cheapest first) that finished its look
and lacks nothing. When none does, the analysis says so.

Four kinds of statement are kept apart: *observed* (a probe returned it),
*inferred* (a comparison of observations), *blocked* or *failed* (a look that
could not be taken) and *unverified* (nothing was observed). Each finding names
the checks it rests on.
"""

from __future__ import annotations

from typing import Any

Row = dict[str, Any]

_SWAP = str.maketrans({"|": "¦", "`": "'", "<": "‹", ">": "›", "*": "∗", "[": "(", "]": ")"})
GENERAL = [
    "An item that none of the observed sources lists would not show up in this comparison.",
    "This is one sample. Another layout or another course may behave differently.",
]


def safe(text: Any, limit: int = 300) -> str:
    """One line that cannot start markup, break a table or close a code span."""
    line = " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())
    line = line.translate(_SWAP)
    return line if len(line) <= limit else line[: limit - 1] + "…"


def code(text: Any) -> str:
    """Text from a sample or a plan, as data."""
    return f"`{safe(text, 120) or ' '}`"


def names(values: list[str], most: int = 6) -> str:
    shown = ", ".join(code(v) for v in values[:most])
    return shown + (f" and {len(values) - most} more" if len(values) > most else "")


def count(n: int, word: str = "item", many: str = "") -> str:
    return f"{n} {word if n == 1 else many or word + 's'}"


def ids(row: Row) -> list[str]:
    return [item["id"] for item in row["items"]]


def _reach(plan: Row, checks: list[Row], by: dict[str, Row]) -> tuple[list[Row], list[Row]]:
    """What each alternative reached, what it lacks, and where two disagree."""
    saw: dict[str, list[str]] = {}  # item -> the checks that observed it
    for row in by.values():
        for ident in dict.fromkeys(ids(row)):
            saw.setdefault(ident, []).append(row["check"])
    ways: list[Row] = []
    places: dict[str, dict[str, set[str]]] = {}
    for alt in plan["alternatives"]:
        looks = [by[c["id"]] for c in checks if c["via"] == alt["id"] and c["id"] in by]
        observed = [r for r in looks if r["status"] == "observed"]
        seen: dict[str, set[str]] = {}
        for row in observed:
            for item in row["items"]:
                seen.setdefault(item["id"], set()).add(item["path"])
        places[alt["id"]] = seen
        ways.append(
            {
                "id": alt["id"],
                "name": alt["name"],
                "checks": [r["check"] for r in looks],
                "observed": [r["check"] for r in observed],
                # A look that reports nothing left to open is this approach's last word.
                "finished": any(not r["more"] for r in observed),
                "open": [r["more"]["why"] for r in observed if r["more"]][-1:],
                "not_seen": [
                    f"{r['check']}: {r['status'].replace('_', ' ')}, {r['detail']}"
                    for r in looks
                    if r["status"] != "observed"
                ],
                "seen": sorted(seen),
                "missing": [],
                "conflicts": [],
            }
        )
    known = sorted({ident for seen in places.values() for ident in seen})
    clashes: list[Row] = []
    for index, way in enumerate(ways):
        mine = places[way["id"]]
        if way["observed"]:
            way["missing"] = [
                {"id": ident, "seen_by": saw[ident]} for ident in known if ident not in mine
            ]
        for other in ways[index + 1 :]:
            theirs = places[other["id"]]
            for ident in sorted(set(mine) & set(theirs)):
                # A finished look is its source's last word: a folder that the
                # other source saw and it did not is a disagreement. What an
                # unfinished look has not reached yet is not.
                differ = (
                    mine[ident].isdisjoint(theirs[ident])
                    or (other["finished"] and mine[ident] - theirs[ident])
                    or (way["finished"] and theirs[ident] - mine[ident])
                )
                if differ:
                    clashes.append(
                        {
                            "id": ident,
                            "a": way["id"],
                            "a_paths": sorted(mine[ident]),
                            "b": other["id"],
                            "b_paths": sorted(theirs[ident]),
                        }
                    )
                    way["conflicts"].append(ident)
                    other["conflicts"].append(ident)
    for way in ways:
        if not way["observed"]:
            way["status"] = "untested"
        elif not way["finished"]:
            way["status"] = "incomplete"
        elif way["missing"]:
            way["status"] = "ruled_out"
        elif way["conflicts"]:
            way["status"] = "conflict"
        else:
            way["status"] = "consistent"
    return ways, clashes


def _judge(
    checks: list[Row], by: dict[str, Row], way_of: dict[str, Row], known: set[str]
) -> tuple[dict[str, str], dict[str, list[str]], dict[str, list[tuple[str, list[str]]]]]:
    """Each prediction against what was observed; what a comparison lacked; and
    what the deeper looks after a check found that it had not."""
    outcome: dict[str, str] = {}
    lacking: dict[str, list[str]] = {}
    deeper: dict[str, list[tuple[str, list[str]]]] = {}
    for check in checks:
        expect, row = check.get("expect"), by.get(check["id"])
        if not expect or row is None:
            continue
        held: bool | None = None
        mine = set(ids(row))
        if row["status"] != "observed":
            pass
        elif expect["op"] == "complete":
            # "This look already lists everything": wrong once a deeper look finds
            # more, right once a deeper look finishes without finding more.
            chain = [
                by[c["id"]]
                for c in checks
                if c.get("root") == check["id"] and by.get(c["id"], {}).get("status") == "observed"
            ]
            reached = set(mine)
            for later in chain:
                new = [i for i in dict.fromkeys(ids(later)) if i not in reached]
                reached.update(new)
                if new:
                    deeper.setdefault(check["id"], []).append((later["check"], new))
            # It answers to every source: an item only another one lists counts too.
            lacking[check["id"]] = sorted(known - reached)
            if check["id"] in deeper or lacking[check["id"]]:
                held = False
            elif not (chain[-1] if chain else row)["more"]:
                held = True
        elif not row.get("ready", True):
            pass  # the source was not ready: its emptiness predicts nothing
        elif expect["op"] == "some":
            held = bool(mine)
        else:
            # The other side: an earlier check, or everything an alternative saw.
            than = expect["than"]
            theirs: set[str] | None = None
            final = True
            if than in way_of:
                if way_of[than]["observed"]:
                    theirs, final = set(way_of[than]["seen"]), way_of[than]["finished"]
            elif than in by and by[than]["status"] == "observed":
                theirs = set(ids(by[than]))
            if theirs is not None:
                if expect["op"] == "more_than":
                    held = len(mine) > len(theirs)
                elif expect["op"] == "covers":
                    held = mine >= theirs
                    lacking[check["id"]] = sorted(theirs - mine)
                else:
                    held = mine == theirs
                    lacking[check["id"]] = sorted(theirs ^ mine)
                if not final and (held or expect["op"] == "same_as"):
                    held = None  # the other side has not finished: too early to say
        outcome[check["id"]] = (
            "inconclusive" if held is None else "held" if held else "contradicted"
        )
    return outcome, lacking, deeper


def _advice(ways: list[Row], known: int) -> Row:
    tested = [w for w in ways if w["observed"]]
    pick = next((w for w in ways if w["status"] == "consistent"), None)
    if pick is None:
        if not tested:
            text = "No recommendation: nothing was observed, so every claim here is unverified."
        elif all(w["status"] == "incomplete" for w in tested):
            text = "No recommendation yet: no approach finished its look within the limits."
        else:
            text = (
                "No single approach was complete and consistent on this sample. Combine the "
                "tested sources and show the gap, or leave this case out and say why: that is "
                "a decision for the person."
            )
        rests = [c for w in tested for c in w["observed"]]
        return {"alternative": None, "text": text, "cross_checked": False, "checks": rests}
    others = [w for w in tested if w is not pick and w["finished"]]
    if others:
        basis = (
            "It is the first listed approach that the evidence did not rule out: it reached all "
            f"of the {count(known)} that any source showed (compared with "
            f"{', '.join(safe(w['name']) for w in others)})."
        )
    else:
        basis = (
            f"It is the only approach that could be observed here, so its {count(known)} could "
            "not be compared with any other source: treat this as unverified."
        )
    return {
        "alternative": pick["id"],
        "text": f"{safe(pick['name'])}. {basis}",
        "cross_checked": bool(others),
        "checks": pick["observed"] + [c for w in others for c in w["observed"]],
    }


def _changed(
    checks: list[Row],
    by: dict[str, Row],
    ways: list[Row],
    beliefs: dict[str, Row],
    judged: tuple[dict[str, str], dict[str, list[str]], dict[str, list[tuple[str, list[str]]]]],
    pick: str | None,
) -> list[Row]:
    """Predictions that failed, and a first choice that was dropped."""
    outcome, lacking, deeper = judged
    way_of = {w["id"]: w for w in ways}
    changed: list[Row] = []
    for check in checks:
        row = by.get(check["id"])
        if row is None or outcome.get(check["id"]) != "contradicted":
            continue
        op, than = check["expect"]["op"], check["expect"].get("than", "")
        other = [than] if than in by else way_of.get(than, {}).get("observed", [])
        if op == "complete":
            found = deeper.get(check["id"], [])
            parts = [f"{names(new)} ({code(where)})" for where, new in found]
            said = ["looking deeper found " + ", then ".join(parts)] if parts else []
            elsewhere = lacking[check["id"]]
            if elsewhere:
                said.append(f"another source lists {names(elsewhere)}")
            what = "; ".join(said)
            holders = [r["check"] for r in by.values() if set(ids(r)) & set(elsewhere)]
            other = [*(where for where, _ in found), *holders]
        elif op == "some":
            what = "it listed nothing"
        elif op == "more_than":
            what = f"{count(len(set(ids(row))))}, no more than {code(than)}"
        elif op == "covers":
            what = f"it lacks {names(lacking[check['id']])}"
        else:
            what = f"they differ in {names(lacking[check['id']])}"
        belief = beliefs.get(check["tests"])
        if belief:
            text = (
                f"I assumed: “{safe(belief['belief'])}” {code(check['id'])} showed otherwise "
                f"({what}). {safe(belief['if_false'])}"
            )
        else:
            text = (
                f"I predicted: “{safe(check['prediction'])}” {code(check['id'])} showed "
                f"otherwise ({what})."
            )
        changed.append(
            {
                "kind": "prediction",
                "check": check["id"],
                "text": text,
                "checks": [check["id"], *other],
            }
        )
    lead = ways[0] if ways else None
    if lead is None or lead["id"] == pick or not any(w["observed"] for w in ways):
        return changed
    rests = list(lead["checks"])
    if lead["status"] == "ruled_out":
        by_whom = sorted({c for m in lead["missing"] for c in m["seen_by"]})
        why = f"It is missing {names([m['id'] for m in lead['missing']])}, which "
        why += f"{names(by_whom)} saw."
        rests += by_whom
    elif lead["status"] == "untested":
        why = "It could not be observed here."
    elif lead["status"] == "incomplete":
        why = "Its look did not finish within the limits."
    else:
        why = f"Another source puts {names(lead['conflicts'])} in a different folder."
    now = (
        f"The recommendation is now “{safe(way_of[pick]['name'])}”."
        if pick
        else "Nothing replaces it yet."
    )
    text = f"I started from “{safe(lead['name'])}”, listed first as the cheapest. {why} {now}"
    changed.append(
        {"kind": "course", "check": "", "text": text, "checks": list(dict.fromkeys(rests))}
    )
    return changed


def _findings(rows: list[Row], ways: list[Row], clashes: list[Row], known: int) -> list[Row]:
    """What was seen and what follows from it, each with the checks it rests on."""
    way_of = {w["id"]: w for w in ways}
    findings: list[Row] = []

    def found(kind: str, text: str, rests: list[str]) -> None:
        findings.append({"kind": kind, "text": text, "checks": list(dict.fromkeys(rests))})

    for row in rows:
        name, here = code(row["check"]), [row["check"]]
        if row["status"] == "observed":
            seen = ids(row)
            text = f"{name} saw {count(len(seen))}"
            if seen:
                text += f": {names(list(dict.fromkeys(seen)))}"
            found("observed", text + (f" ({safe(row['note'])})." if row["note"] else "."), here)
            for ident in sorted({i for i in seen if seen.count(i) > 1}):
                times = "twice" if seen.count(ident) == 2 else f"{seen.count(ident)} times"
                text = f"{name} lists {code(ident)} {times}: its {count(len(seen), 'row')} "
                found("observed", text + f"hold {count(len(set(seen)))}.", here)
        elif row["status"] == "blocked":
            found("blocked", f"{name} could not look: {safe(row['detail'])}.", here)
        elif row["status"] == "not_run":
            found("unverified", f"{name} was not run: {safe(row['detail'])}.", here)
        else:
            found("failed", f"{name} gave no result: {safe(row['detail'])}.", here)
    everyone = [c for w in ways for c in w["observed"]]
    for way in ways:
        if way["status"] == "ruled_out":
            by_whom = sorted({c for m in way["missing"] for c in m["seen_by"]})
            text = f"“{safe(way['name'])}” is missing {names([m['id'] for m in way['missing']])}"
            found("inferred", f"{text}, which {names(by_whom)} saw.", [*way["observed"], *by_whom])
        elif way["status"] == "consistent" and any(w["observed"] for w in ways if w is not way):
            text = f"“{safe(way['name'])}” reached all of the {count(known)} that any source "
            found("inferred", text + "showed, in the same folders.", everyone)
    for clash in clashes:
        a, b = way_of[clash["a"]], way_of[clash["b"]]
        found("inferred", _clash(clash, a, b), [*a["observed"], *b["observed"]])
    return findings


def _clash(clash: Row, a: Row, b: Row) -> str:
    return (
        f"{code(clash['id'])} is in {names(clash['a_paths'])} according to “{safe(a['name'])}” "
        f"and in {names(clash['b_paths'])} according to “{safe(b['name'])}”."
    )


def _unknowns(
    plan: Row,
    checks: list[Row],
    by: dict[str, Row],
    ways: list[Row],
    clashes: list[Row],
    beliefs: list[Row],
) -> list[str]:
    way_of = {w["id"]: w for w in ways}
    unknowns = [scope_line(plan)] if plan.get("scope") else []
    unknowns += [
        _clash(c, way_of[c["a"]], way_of[c["b"]]) + " One of them is wrong, or the item moved."
        for c in clashes
    ]
    for check in checks:
        row = by.get(check["id"])
        if row is not None and row["status"] == "not_run":
            unknowns.append(
                f"{code(check['id'])} was not run ({safe(row['detail'])}): "
                f"{safe(check['question'])}"
            )
    for way in ways:
        if way["status"] == "untested":
            why = "; ".join(safe(text) for text in way["not_seen"]) or "no check ran"
            unknowns.append(f"“{safe(way['name'])}” was not tested ({why}).")
        elif way["status"] == "incomplete":
            still = safe("".join(way["open"]))
            unknowns.append(f"“{safe(way['name'])}” did not finish its look: {still}.")
    unknowns += [f"Unverified: {safe(b['belief'])}" for b in beliefs if b["status"] == "unverified"]
    if any(w["observed"] for w in ways):
        unknowns += GENERAL
    return unknowns


def scope_line(plan: Row) -> str:
    """What was looked into, when that is less than what was asked."""
    return (
        f"Looked into: {safe(plan['scope']).rstrip('.?').lower()}. Anything else in the "
        "request was not looked into."
    )


def _next(checks: list[Row], rows: list[Row], ways: list[Row], clashes: list[Row]) -> str:
    people = [c for c in checks if not c["probe"] and c["needs"]]
    if people:
        return f"Ask the person: {safe(people[0]['needs'])}"
    if clashes:
        return f"Find out where {code(clashes[0]['id'])} really is, then run these checks again."
    if any(r["status"] == "not_run" for r in rows):
        return "Run again with a higher limit (--max-checks), so that every check runs."
    if not any(w["observed"] for w in ways):
        return (
            "Get a disposable sample of the real thing, with no credentials or private content, "
            "and run this again with --sample."
        )
    return (
        "Repeat these checks on a second sample with a different layout before building. "
        "Stop if an item goes missing, changes folder, or the recommendation changes."
    )


def listing(checks: list[Row]) -> bool:
    """Whether these checks list items (the ``portal.*`` probes). Anything else,
    a plan without a single probe included, is weighed as measurements."""
    from forge.discovery import probes

    return any(probes.kind(check["probe"]) == "items" for check in checks)


def analyse(plan: Row, checks: list[Row], rows: list[Row], context: Row | None = None) -> Row:
    """Everything the report says, from the plan and the observations alone
    (and, for a search of documents, from what that search recorded)."""
    if not listing(checks):
        from forge.discovery import weigh

        return weigh.analyse(plan, checks, rows, context)
    by = {row["check"]: row for row in rows}
    ways, clashes = _reach(plan, checks, by)
    known = sorted({ident for w in ways for ident in w["seen"]})
    judged = _judge(checks, by, {w["id"]: w for w in ways}, set(known))
    outcome = judged[0]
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
        beliefs.append({**belief, "status": status, "checks": tested})
    advice = _advice(ways, len(known))
    listed = {
        "known": known,
        "alternatives": [{k: v for k, v in w.items() if k != "open"} for w in ways],
        "assumptions": beliefs,
        "expectations": outcome,
        "recommendation": advice,
        "changed": _changed(
            checks, by, ways, {b["id"]: b for b in beliefs}, judged, advice["alternative"]
        ),
        "findings": _findings(rows, ways, clashes, len(known)),
        "conflicts": clashes,
        "unknowns": _unknowns(plan, checks, by, ways, clashes, beliefs),
        "next_check": _next(checks, rows, ways, clashes),
    }
    iteration = (context or {}).get("iteration")
    if iteration:
        # Iteration was asked for, and a plan that lists items compares no
        # options: the rounds had nothing to work on, and the record says so.
        from forge.discovery import iterate

        listed["iteration"] = iterate.unused(iteration)
    return listed
