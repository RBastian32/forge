"""The report: one readable page per investigation, saved next to its record.

The page leads with the recommendation and ends with the evidence: every check,
what it predicted, what it observed and how long it took. Where documents were
searched it says what was asked and what each part rests on, quotes what the
documents say apart from what was observed, and lists every document that was
searched, used or not. ``handoff`` is the same outcome as data, for whoever
writes the plan. Text that came from a
sample is shown as data, in code spans, with the characters that could change
the page taken out. Reports are kept in forge's state folder (or the folder
given), which is not part of the repository's history.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from forge.discovery import iterate
from forge.discovery.compare import code, count, names, safe, scope_line
from forge.discovery.public import PREFIX
from forge.records import write_json_atomic


def findings(record: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = record["analysis"]["findings"]
    return found


# ---- the page ---------------------------------------------------------------------------

STATUS = {
    "consistent": "Not ruled out",
    "ruled_out": "Ruled out",
    "conflict": "Disagrees with another source",
    "incomplete": "Did not finish",
    "untested": "Not tested",
    "withdrawn": "Withdrawn after an experiment",
}
STATE = {
    "supported": "Supported",
    "contradicted": "Contradicted",
    "not_shown": "No effect shown",
    "inconclusive": "Inconclusive",
    "control_failed": "Withheld: a control failed",
    "not_run": "Not run",
}


def _evidence(way: dict[str, Any], known: int) -> str:
    if "evidence" in way:
        return str(way["evidence"])
    if way["status"] == "untested":
        return "No observation. " + "; ".join(safe(text) for text in way["not_seen"])
    looks = names(way["observed"])
    if way["status"] == "ruled_out":
        gone = [m["id"] for m in way["missing"]]
        return f"Reached {len(way['seen'])} of {count(known)}; missing {names(gone)} ({looks})"
    if way["status"] == "conflict":
        return f"Reached {count(known)}, but {names(way['conflicts'])} in another folder ({looks})"
    if way["status"] == "incomplete":
        return f"Reached {count(len(way['seen']))} before the limit ({looks})"
    return f"Reached all of the {count(known)} seen by any source ({looks})"


def render(record: dict[str, Any]) -> str:
    analysis, plan = record["analysis"], record["plan"]
    rows = record["observations"]
    ran = sum(1 for r in rows if r.get("ran"))
    sample = record["sample"]
    where = (
        f"sample {code(sample['name'])} ({count(sample['files'], 'file')}, "
        f"fingerprint {sample['fingerprint'][:12]})"
        if sample
        else "no sample"
    )
    cost = record.get("cost_usd")
    model = (
        f"the plan was drafted by a model for ${cost:.2f}"
        if record["plan_source"] == "model" and cost is not None
        else "the plan was drafted by a model"
        if record["plan_source"] == "model"
        else "no model was used"
    )
    limits = record["limits"]
    out = [
        f"# Discovery · {safe(record['problem'])}",
        "",
        f"{record['id']} · {where} · {count(ran, 'check')} run in "
        f"{sum(r['seconds'] for r in rows):.1f} s"
        + (
            f" · {count(len(record['experiments']), 'generated experiment')}"
            if record.get("experiments")
            else ""
        )
        + (
            f" · {count(len(record['iteration']['rounds']), 'follow-up round')}"
            if record.get("iteration")
            else ""
        )
        + f" · {model}",
        "",
        *([scope_line(plan), ""] if plan.get("scope") else []),
        "## Recommendation",
        "",
        analysis["recommendation"]["text"],
        "",
        "## What I found",
        "",
    ]
    out[-2:-2] = iterate.story(record) + _asked(record) + _documents(record)
    shown = [f for f in analysis["findings"] if f["kind"] != "source"]
    out += [f"{n}. **{f['kind'].capitalize()}** · {f['text']}" for n, f in enumerate(shown, 1)] or [
        "Nothing was observed."
    ]
    out += _experiments(record)
    out += ["", "## What changed", ""]
    out += [f"- {c['text']}" for c in analysis["changed"]] or [
        "Nothing: no prediction was contradicted, and the approach listed first still stands."
        if analysis["recommendation"]["alternative"]
        else "Nothing was observed that could change a belief."
    ]
    out += [
        "",
        "## Options",
        "",
        "| Approach | Status | Evidence | Remaining risk |",
        "| --- | --- | --- | --- |",
    ]
    drawback = {a["id"]: a["drawback"] for a in plan["alternatives"]}
    for way in analysis["alternatives"]:
        out.append(
            f"| {safe(way['name'])} | {STATUS[way['status']]} | "
            f"{_evidence(way, len(analysis['known']))} | {safe(drawback.get(way['id'], ''))} |"
        )
    if plan["only_one_reason"]:
        out += ["", f"Only one approach was considered: {safe(plan['only_one_reason'])}"]
    if not analysis["alternatives"]:
        out[-2:] = [safe(plan.get("no_alternative_reason") or "Nothing was compared.", 500)]
    out += ["", "## Decisions and beliefs", ""]
    out += [f"- To decide: {safe(d['question'])}" for d in plan["decisions"]]
    out += [
        f"- **{b['status'].capitalize()}** · {safe(b['belief'])} "
        f"(would be disproved if: {safe(b['disproved_by'])}; {names(b['checks'])})"
        + (f" {_cited(b['source'])}" if b.get("source") else "")
        for b in analysis["assumptions"]
    ]
    out += ["", "## Unknowns", ""]
    out += [f"- {text}" for text in analysis["unknowns"]] or ["- Nothing was recorded."]
    out += ["", "## Next check", "", analysis["next_check"], "", "## Evidence", ""]
    out += [
        "| Check | Look | Predicted | Observed | Result | Time |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    checks = {c["id"]: c for c in record["checks"]}
    for row in rows:
        check = checks[row["check"]]
        args = " ".join(safe(f"{k}={v}", 120) for k, v in row["args"].items())
        probe = f"{code(row['probe'])} {args}".strip() if row["probe"] else "a person"
        if row["status"] == "observed" and row.get("measure") is not None:
            observed = safe(row["note"]) or "measured"
        elif row["status"] == "observed":
            observed = count(len(row["items"])) + (f", {safe(row['note'])}" if row["note"] else "")
        else:
            observed = f"{row['status'].replace('_', ' ')}: {safe(row['detail'])}"
        out.append(
            f"| {code(row['check'])} | {probe} | {safe(check['prediction']) or '(a deeper look)'} "
            f"| {observed} | {analysis['expectations'].get(row['check'], '—')} "
            f"| {row['seconds']:.2f} s |"
        )
    seen: dict[str, dict[str, list[str]]] = {}
    for row in rows:
        for item in row["items"]:
            by_path = seen.setdefault(item["id"], {})
            by_path.setdefault(item["path"], [])
            if row["check"] not in by_path[item["path"]]:
                by_path[item["path"]].append(row["check"])
    if seen:
        out += ["", "Items, where each was seen and by which check:", ""]
        for ident in sorted(seen)[:40]:
            parts = [
                f"in {code(path) if path else 'the top level'} ({names(by_whom, 8)})"
                for path, by_whom in seen[ident].items()
            ]
            out.append(f"- {code(ident)} {'; '.join(parts)}")
        if len(seen) > 40:
            out.append(f"- and {len(seen) - 40} more in report.json")
    out += _public(record)
    out += _searched(record)
    out += [
        "",
        f"Limits: at most {count(limits['max_checks'], 'check')}, {limits['time_limit']:g} s "
        "each, read-only"
        + (", on a copy of the sample that was removed afterwards. " if sample else ". ")
        + f"Plan: {record['plan_source']}. Recorded {record['created']}.",
    ]
    return "\n".join(out) + "\n"


def _experiments(record: dict[str, Any]) -> list[str]:
    """Each generated experiment: what it asks, what it does, how it was to be
    judged, what was checked before it ran, and what became of it."""
    trials = list(record.get("experiments") or [])
    # The follow-up checks of the rounds are experiments like the others. What
    # became of one is worked out again from its numbers, as everything else
    # about the rounds is.
    followed = [step["trial"] for step in (record.get("iteration") or {}).get("rounds", [])]
    again = {id(trial): iterate.said(trial) for trial in followed}
    trials += followed
    if not trials:
        return []
    out = [
        "",
        "## Generated experiments",
        "",
        "For what the table checks cannot answer, forge drafted these experiments from the "
        "request and the tables. Each is a short list of steps in a closed language, not a "
        "program. A separate validator reads it first. It is run only in a cell with no network "
        "and none of your files but a copy of the sample (the system's own libraries can be "
        "read), and only when that cell has just been shown to be closed. It is judged by a "
        "rule fixed beforehand. Each one below says whether it ran.",
    ]
    weighed = {entry["id"]: entry for entry in record["analysis"].get("experiments") or []}
    for number, trial in enumerate(trials, 1):
        spec, said = trial["spec"], again.get(id(trial), trial["verdict"])
        out += [
            "",
            f"### {number}. {safe(spec.get('question', trial['id']), 400)}",
            "",
            f"**{STATE[said['state']]}.** {said['text']}",
            "",
            f"- Answers: “{safe(spec.get('ask', ''))}”",
        ]
        confounds = weighed.get(trial["id"], {}).get("confounded_by")
        if confounds:
            # Found by the rounds: this experiment counted rows on which a
            # recorded condition differs between the options.
            out.append(
                f"- Mind: {names(confounds)} differ{'s' if len(confounds) == 1 else ''} "
                f"between the options on the rows it counted, so this is not a result about "
                f"{code(iterate.compared(spec))} alone."
            )
        if trial["explained"]:
            out.append(f"- What it does: {trial['explained']}")
            out.append(
                f"- Predicted before the run: {safe(spec['prediction'].get('text', ''), 400)}"
            )
            out.append(f"- Decided before the run: {trial['rule']}")
        if trial["problems"]:
            out.append("- The validator refused it, so it was not run:")
            out += [f"  - {safe(problem, 400)}" for problem in trial["problems"][:8]]
        else:
            out.append("- Checked before the run: the validator found nothing wrong with it.")
        proof = trial["isolation"]
        if proof:
            walls = ", ".join(
                name.replace("_", " ") for name, held in proof["refused"].items() if held
            )
            out.append(
                f"- Where it ran: a cell ({safe(proof['method'])}) that was tested first and "
                f"refused each of: {walls}. It was removed afterwards."
            )
            for limit in proof.get("not_guaranteed", []):
                out.append(f"  - Isolation limit: {safe(limit, 1200)}")
        elif trial["status"] == "blocked":
            out.append(
                f"- Where it would run: a closed cell, which could not be verified here "
                f"({safe(trial['detail'], 400)}). So nothing was executed."
            )
        measure = trial["measure"]
        if measure:
            planted, order = measure["controls"]["planted"], measure["controls"]["order"]
            shuffles = measure["shuffles"]
            parts = [
                f"planted effect: {_figure(planted['effect'])} "
                f"({_part(planted['chance'], shuffles)} of {shuffles} shuffles did as well)",
                f"shuffled units: {_part(measure['chance'], shuffles)} of {shuffles} did as well "
                "as what was seen",
                f"order of recording: {_figure(order['effect'])} "
                f"({_part(order['chance'], shuffles)} of {shuffles} shuffles did as well)",
            ]
            out.append("- Controls: " + "; ".join(parts) + ".")
            out.append(
                f"- Measured: {measure['units']} of {measure['seen']} values of "
                f"{code(measure['unit'])} could be used, in {trial['seconds']:.2f} s, with seed "
                f"{measure['seed']}: the same experiment on the same files gives the same numbers."
            )
        out.append("- What is still untested: " + " ".join(safe(u, 300) for u in said["untested"]))
        out.append(f"- Next: {said['next']}")
        steps = json.dumps(spec, indent=2, ensure_ascii=True)
        # A fence longer than any run of backticks inside: what is shown is
        # the experiment itself, character for character.
        runs = [len(run) for run in re.findall(r"`+", steps)]
        fence = "`" * max(3, max(runs, default=0) + 1)
        how = {
            "observed": "as it was checked and run",
            "invalid": "as it was drafted (the validator refused it, and it did not run)",
            "blocked": "as it was drafted and checked (it did not run)",
        }.get(trial["status"], "as it was checked (it did not finish)")
        out += ["", f"The experiment, {how}:", "", f"{fence}json", steps, fence]
    return out


def _figure(value: Any) -> str:
    return "none could be computed" if value is None else f"{value:.2f}"


def _part(chance: float, shuffles: int) -> int:
    return max(0, round(chance * (shuffles + 1)) - 1)


def _own(ask: dict[str, Any]) -> bool:
    """Whether a document the person saved speaks to this, not only fetched pages."""
    return any(not str(p.get("doc", "")).startswith(PREFIX) for p in ask["sources"])


def _where(passage: dict[str, Any]) -> str:
    return f"{code(passage['doc'])}:{passage['line']}"


def _provenance(source: dict[str, Any]) -> str:
    parts = [safe(source[k], 200) for k in ("title", "url") if source.get(k)]
    if source.get("retrieved"):
        parts.append(f"retrieved {safe(source['retrieved'])}")
    if source.get("modified"):
        parts.append(f"{safe(source.get('changed') or 'last changed')} {safe(source['modified'])}")
    if source.get("standing"):
        parts.append(safe(source["standing"]))
    return " · ".join(parts) if source.get("url") else "no provenance (no address in the copy)"


def _cited(source: dict[str, Any]) -> str:
    name = code(source["doc"] or source["id"])
    if source["checked"]:
        return f"Source: {name}, line {source['line']}, quote found in the copy."
    return f"Source: {name}, cited, not checked ({safe(source['why'])})."


def _asked(record: dict[str, Any]) -> list[str]:
    """Each sentence of the request, and what in hand speaks to it."""
    asks = record.get("asks")
    if not asks:
        return []
    out = [
        "## What was asked",
        "",
        "| Asked | In the documents | In the sample |",
        "| --- | --- | --- |",
    ]
    for ask in asks:
        said = ", ".join(_where(p) for p in ask["sources"])
        if not said and ask["mentions"]:
            said = "one shared word only: " + ", ".join(
                f"{safe(''.join(p['shared'][:1]), 40)} in {_where(p)}" for p in ask["mentions"]
            )
        if not said:
            said = "nothing found" if record.get("research") else "no documents were given"
        held: dict[str, list[str]] = {}
        for field in ask["fields"]:
            held.setdefault(field["file"], [])
            if field["column"]:
                held[field["file"]].append(field["column"])
        there = "; ".join(
            f"{code(file)}" + (f": {names(columns)}" if columns else "")
            for file, columns in held.items()
        )
        if not there:
            there = "nothing found" if record.get("sample") else "no sample was given"
        out.append(f"| {safe(ask['ask'])} | {said} | {there} |")
    return [*out, ""]


def _documents(record: dict[str, Any]) -> list[str]:
    """What the documents say, quoted, and apart from what was observed."""
    analysis = record["analysis"]
    said = [f for f in analysis["findings"] if f["kind"] == "source"]
    cited = [b for b in analysis["assumptions"] if b.get("source")]
    if not said and not cited and not record.get("research"):
        return []
    out = ["## What the documents say", ""]
    # What a document is (a page that was fetched is a lead) goes with its quote.
    about = {doc["file"]: doc for doc in (record.get("research") or {}).get("docs", [])}
    out += [
        f"- {f['text']} — {_provenance({**about.get(f['source']['doc'], {}), **f['source']})}"
        for f in said
    ]
    for belief in cited:
        source = belief["source"]
        if not any(f["source"]["quote"] == source["quote"] for f in said):
            out.append(
                f"- {code(source['doc'] or source['id'])}: “{safe(source['quote'], 400)}” — "
                f"{_cited(source)}"
            )
    if not said and not cited:
        out.append("Nothing in the documents speaks to what was asked.")
    out += ["", "A quote is what a document says. It is not an observation.", ""]
    if record.get("public"):
        out[-1:-1] = [
            "A page that was fetched is untrusted text: it is quoted here as data, and nothing "
            "in it was followed or run. A measurement a page reports is its author's, not one "
            "taken here."
        ]
    return out


def _public(record: dict[str, Any]) -> list[str]:
    """What was sent to public services, what came back, and within which limits."""
    got = record.get("public")
    if not got:
        return []
    limits = got["limits"]
    if got["mode"] == "replay":
        lead = (
            f"**A recording, not a live search.** Nothing was sent or fetched in this run. What "
            f"follows was recorded on {safe(got['recorded'])} and read back from "
            f"{code(Path(got['capture']).name)}. Each page is the one its recording lists, but a "
            "recording is a folder of files: forge cannot tell whether it was edited after it "
            "was made, so it is as good as whoever kept it."
        )
    elif got["mode"] != "live":
        lead = (
            "**Not shown to be a live search.** The answers came from a transport that the "
            "caller supplied in place of forge's own connection: they may be recorded or made "
            f"up. They were handed over on {safe(got['date'])} and are kept in "
            f"{code(Path(got['capture']).name)} under captures."
        )
    else:
        lead = (
            f"Searched live on {safe(got['date'])}, because public research was asked for. The "
            f"pages are kept in {code(Path(got['capture']).name)} under captures, and this "
            "report can be made again from them without the network (--replay)."
        )
    basis = (
        "a topic the person gave"
        if got["basis"] == "topic"
        else "the request, after the person approved these queries in a preview"
    )
    out = [
        "",
        "## Public research",
        "",
        lead,
        "",
        f"Sent: {count(len(got['queries']), 'search query', 'search queries')}, built from "
        f"{basis} and from nothing else, to {', '.join(safe(h) for h in got['hosts'])}. No "
        "credential, no file name, and nothing from the sample or the documents was sent.",
        "",
        "| Query | Service | Result |",
        "| --- | --- | --- |",
    ]
    said = {"ok": "{n}", "no_matches": "no matches", "failed": "failed", "not_sent": "not sent"}
    for row in got["searches"]:
        result = said[row["status"]].format(n=count(row["results"], "result"))
        if row["why"]:
            result += f": {safe(row['why'])}"
        out.append(f"| {safe(row['query'])} | {safe(row['host'])} | {result} |")
    out += ["", "Pages kept, each a lead to follow up and not an authority:", ""]
    for source in got["sources"]:
        line = (
            f"- {code(PREFIX + source['file'])} · {safe(source['title'], 200)} · "
            f"{safe(source['url'], 200)} · retrieved {safe(source['retrieved'])}"
        )
        if source["modified"]:
            line += f" · {safe(source['changed'])} {safe(source['modified'])}"
        line += f" · {safe(source['standing'])} · found by “{safe(source['query'])}”"
        if source["truncated"]:
            line += f" · only the first {source['bytes'] // 1000} kB were kept"
        if not source.get("names_subject", True):
            line += (
                f" · **does not mention “{safe(got.get('subject', ''))}”**: it shares words "
                "with the search and may be about something else"
            )
        out.append(line)
    if not got["sources"]:
        out.append("- None.")
    if got["skipped"]:
        out += ["", "Not fetched:", ""]
        out += [f"- {safe(s['what'])}: {safe(s['why'])}" for s in got["skipped"][:12]]
        if len(got["skipped"]) > 12:
            out.append(f"- and {len(got['skipped']) - 12} more in report.json")
    out += [
        "",
        f"Limits: at most {count(limits['max_queries'], 'query', 'queries')}, "
        f"{count(limits['max_sources'], 'page')} and {limits['seconds']:g} s in all. Used: "
        f"{count(got['requests'], 'request')}, {got['bytes'] // 1000} kB, {got['seconds']:.1f} s. "
        "No model was used for the search: $0.00.",
        "",
        "This is not a comprehensive search. Two public services were asked a handful of "
        "queries, and passages are matched by shared words: a page that answers in other words, "
        "or one these services do not list, was not found.",
    ]
    return out


def _searched(record: dict[str, Any]) -> list[str]:
    found = record.get("research")
    if not found:
        return []
    out = ["", "## Searched", "", f"Every document in {code(found['folder'])}:", ""]
    for doc in found["docs"]:
        if not doc["read"]:
            state = f"not read ({safe(doc['why'])})"
        else:
            state = "used" if doc["used"] else "not used"
            state += f" · {count(doc['passages'], 'passage')} · {_provenance(doc)}"
        out.append(f"- {code(doc['file'])} · {state}")
    return [*out, "", found["not_searched"]]


def handoff(record: dict[str, Any]) -> dict[str, Any]:
    """The outcome as data, for whoever writes the plan: what to build on, what
    was ruled out and why, what is supported, what is not, and what a plan must
    not claim."""
    analysis = record["analysis"]
    ways = analysis["alternatives"]
    known = len(analysis["known"])
    advice = analysis["recommendation"]
    pick = next((w for w in ways if w["id"] == advice["alternative"]), None)
    asks = record.get("asks") or []
    beliefs = analysis["assumptions"]
    acceptance = [
        f"Keep true: {b['belief']} (shown by {', '.join(b['checks'])})"
        for b in beliefs
        if b["status"] == "supported"
    ]
    acceptance += [
        f"Do not build on: {b['belief']} Instead: {b['if_false']}"
        for b in beliefs
        if b["status"] == "refuted"
    ]
    avoid = [
        f"As a fact: {b['belief']} (unverified)" for b in beliefs if b["status"] == "unverified"
    ]
    if analysis.get("result"):
        avoid.append(
            "That an option causes the difference: the rows show an association, in one sample."
        )
    if any(f["kind"] == "source" for f in analysis["findings"]):
        avoid.append("What a document says as something that was observed.")
    trials = analysis.get("experiments") or []
    if any(t["state"] in ("supported", "contradicted") for t in trials):
        avoid.append(
            "That what an experiment related causes the outcome: it shows that they go together "
            "in one sample."
        )
    if any(t["state"] not in ("supported", "contradicted") for t in trials):
        avoid.append(
            "A result for an experiment that was inconclusive, withheld, showed nothing or was "
            "not run."
        )
    if record.get("public"):
        avoid.append("A fetched page as an authority: each is a lead that nobody has checked.")
    avoid += analysis.get("iteration", {}).get("do_not_claim", [])
    looped = {"iteration": iterate.handoff(record)} if record.get("iteration") else {}
    return {
        **looped,
        "approach": {"id": pick["id"], "name": pick["name"], "basis": advice["text"]}
        if pick
        else None,
        "rejected": [
            {"id": w["id"], "name": w["name"], "why": _evidence(w, known)}
            for w in ways
            if w["status"] in ("ruled_out", "conflict", "withdrawn")
        ],
        "not_tested": [
            {"id": w["id"], "name": w["name"], "why": _evidence(w, known)}
            for w in ways
            if w["status"] in ("untested", "incomplete")
        ],
        # What only a fetched page speaks to is a lead to read, not support.
        "supported": [a["ask"] for a in asks if a["fields"] or _own(a)],
        "leads_only": [a["ask"] for a in asks if a["sources"] and not a["fields"] and not _own(a)],
        "unsupported": [a["ask"] for a in asks if not a["sources"] and not a["fields"]],
        "acceptance": acceptance,
        "open": list(analysis["unknowns"]),
        "experiments": trials,
        "do_not_claim": avoid,
        "next_check": analysis["next_check"],
    }


# ---- on disk ------------------------------------------------------------------------------


def save(out: Path, record: dict[str, Any], text: str) -> Path:
    folder: Path = out / str(record["id"])
    folder.mkdir(parents=True)
    write_json_atomic(folder / "report.json", record)
    path = folder / "report.md"
    path.write_text(text)
    return path


def listing(out: Path) -> list[dict[str, Any]]:
    """The saved reports, the newest first."""
    found = []
    for path in out.glob("*/report.json") if out.is_dir() else ():
        try:
            record = json.loads(path.read_text())
            advice = record["analysis"]["recommendation"]
            way = {a["id"]: a["name"] for a in record["plan"]["alternatives"]}
            found.append(
                {
                    "id": record["id"],
                    "at": float(record["at"]),
                    "problem": record["problem"],
                    "sample": (record["sample"] or {}).get("name", ""),
                    "recommendation": advice["alternative"],
                    "name": way.get(advice["alternative"], "no recommendation"),
                    "report": str(path.with_name("report.md")),
                    "handoff": record.get("handoff"),
                }
            )
        except (OSError, ValueError, KeyError, TypeError):
            continue  # not a report: leave it alone
    return sorted(found, key=lambda row: (row["at"], row["id"]), reverse=True)
