"""Discovery: look before a plan is written, and report what was seen.

Four steps, each in its own modules:

1. *Investigation* (``triage``, ``plan``): from what the person wants, before a
   solution is chosen, the decisions to take, the beliefs that could be wrong,
   the alternatives and a check that could show each one wrong. A routine edit
   skips all of it.
2. *Evidence* (``research``, ``draft``): for a goal in any subject, forge does
   the first step itself. It searches a folder of saved documents for what
   they say about each sentence of the request, takes a first look at the
   sample's tables, and drafts the checks from those. A sample that a kit
   understands (``probes.draft``) still gets that kit.
3. *Experiments* (``probes``, ``tables``, ``experiment``): the checks run as
   bounded, read-only probes on a disposable copy of a sample. What they
   return is recorded as it is, failures included.
4. *The report* (``compare``, ``weigh``, ``report``): what the documents say
   and what was observed, kept apart; the alternatives, what changed, what is
   still unknown, a recommendation and the next check, saved outside the
   repository's history, with a summary the planning helper can plan from.

Investigating gives no permission to build: nothing here creates, assigns or
changes a task, and a plan cannot name anything to run but a registered probe.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forge.discovery import (
    compare,
    draft,
    experiment,
    lab,
    public,
    recipe,
    report,
    research,
    triage,
)
from forge.discovery import iterate as rounds
from forge.discovery import plan as planning
from forge.records import now_iso

DEMO_PROBLEM = "Bring my course materials into one library"


@dataclass
class Outcome:
    kind: str  # "skipped", "needs-evidence", "refused", "preview" or "report"
    message: str
    record: dict[str, Any] | None = None
    path: Path | None = None
    # For a preview of public research: the queries and the code that approves them.
    more: dict[str, Any] | None = None


def samples() -> dict[str, Path]:
    """The fictional samples that ship with forge, by name."""
    root = Path(__file__).resolve().parents[1] / "data" / "discovery"
    return {p.name: p for p in sorted(root.iterdir()) if p.is_dir()}


def _ident(problem: str, out: Path) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", problem.casefold()).strip("-")[:32].strip("-") or "look"
    base = f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}"
    name, n = base, 1
    while (out / name).exists():
        n += 1
        name = f"{base}-{n}"
    return name


def limits_problem(max_checks: int, time_limit: float) -> str:
    """Why these limits cannot be used, or "". Asked before anything is spent."""
    if 1 <= max_checks <= experiment.MOST_CHECKS and 0 < time_limit <= experiment.MOST_TIME:
        return ""
    return (
        f"An investigation stays small: at most {experiment.MOST_CHECKS} checks "
        f"(--max-checks) of at most {experiment.MOST_TIME:g} s each (--time-limit)."
    )


def investigate(
    problem: str,
    *,
    out: Path,
    sample: Path | None = None,
    docs: Path | None = None,
    plan: Any = None,
    source: str = "a plan file",
    max_checks: int = experiment.MAX_CHECKS,
    time_limit: float = experiment.TIME_LIMIT,
    say: Callable[[str], None] | None = None,
    cost: float | None = None,
    web: str = "",
    topic: str = "",
    approve: str = "",
    replay: Path | None = None,
    web_limits: dict[str, Any] | None = None,
    transport: public.Send | None = None,
    experiments: bool = True,
    iterate: bool = False,
    max_rounds: int = rounds.ROUNDS,
    iterate_seconds: float = rounds.SECONDS,
) -> Outcome:
    """Investigate ``problem`` and save a report under ``out``.

    Giving a sample, documents or a plan is asking for a look. Without any, a
    routine request is passed straight on, and a goal is told what it asks for
    and what to bring. With documents or a sample and no plan, the plan is
    drafted here: by the kit when the sample is one a kit understands, and
    otherwise from the request, the documents and a first look at the sample.

    Nothing is sent anywhere unless ``web`` says so. ``web="preview"`` shows
    the search queries that would be sent and sends nothing. ``web="public"``
    searches public sources (``public``) for a ``topic`` the person gave, or
    for the queries of a preview they approved by its code (``approve``); the
    pages are searched together with the documents. ``replay`` reads a saved
    recording of such a search instead, with no network.

    With a sample of tables, experiments are generated for what the table
    probes cannot answer (``lab``): vetted, run in a cell that is shown to be
    closed, and judged by a rule fixed before they ran. Where the cell cannot
    be verified they are shown and not run. ``experiments=False`` leaves the
    step out.

    ``iterate=True`` goes on after that first pass (``iterate``): for a
    comparison that is still open it designs a follow-up check from what was
    observed, has it validated, runs it in the same cell, and records what
    changed, for at most ``max_rounds`` rounds that share ``iterate_seconds``
    and what the first pass left of ``max_checks``. Without it nothing here is
    different from one pass.
    """
    tell = say or (lambda line: None)
    if wrong := limits_problem(max_checks, time_limit):
        return Outcome("refused", wrong)
    if iterate:
        if wrong := rounds.limits_problem(max_rounds, iterate_seconds):
            return Outcome("refused", wrong)
        if not experiments:
            return Outcome(
                "refused",
                "Iteration designs and runs follow-up experiments, so it cannot be combined "
                "with --no-experiment.",
            )
    bounds = dict(web_limits or {})
    queries: list[str] = []
    if web not in ("", "preview", "public"):
        return Outcome("refused", "Public research is asked for with preview or public.")
    if wrong := public.limits_problem(bounds):
        return Outcome("refused", wrong)
    if web and replay is not None:
        return Outcome("refused", "Give --research or --replay, not both: live or a recording.")
    if web:
        # Before anything else, and before anything is sent: what would leave.
        try:
            queries = public.queries(
                topic.strip() or problem,
                int(bounds.get("max_queries", public.MAX_QUERIES)),
                request=not topic.strip(),
            )
        except public.Refused as exc:
            return Outcome("refused", str(exc))
        basis = "the topic you gave" if topic.strip() else "your request"
        if web == "preview":
            return Outcome(
                "preview",
                public.preview(queries, basis, bounds),
                more={
                    "queries": queries,
                    "code": public.code(queries),
                    "hosts": list(public.HOSTS),
                },
            )
        if not topic.strip() and approve.strip() != public.code(queries):
            return Outcome(
                "refused",
                "Nothing was sent. A request is not searched for as it is: it may hold words that "
                'should stay here. Either name the public subject yourself (--topic "<words>"), '
                "or look at the queries first (--research preview) and send exactly those with "
                "the code it gives (--research public --approve <code>).",
            )
    for given, what in ((sample, "the sample"), (docs, "the documents"), (replay, "the recording")):
        if given is not None and out.resolve().is_relative_to(given.resolve()):
            # The input stays as it was: a report inside it would change the next look.
            return Outcome(
                "refused",
                f"Reports cannot be kept inside {what}: choose another folder for --out.",
            )
    if isinstance(plan, dict):
        # The person's own words win over the wording in a draft.
        if problem.strip():
            plan = {**plan, "problem": problem}
        problem = str(plan.get("problem") or "")
    found = triage.triage(problem)
    if plan is None and sample is None and docs is None and not web and replay is None:
        if not found.needed:
            return Outcome(
                "skipped",
                "No investigation needed: this reads as a routine change, an edit to something "
                "that exists and nothing more. Go straight to the plan. To look anyway, give "
                "--sample, --docs, --plan or --ask.",
            )
        asked = "\n".join(f"  {n}. {ask}" for n, ask in enumerate(found.asks, 1))
        return Outcome(
            "needs-evidence",
            "This needs a look before a plan, because "
            + "; and ".join(found.reasons)
            + f".\n\nWhat it asks for:\n{asked}\n\n"
            "Nothing was searched and nothing was run: there is nothing to look at yet, so "
            "none of this is supported or ruled out. Bring any of these:\n"
            "  --docs DIR     a folder of saved documents (each may start with Source: <address> "
            "and Retrieved: <date>); forge searches all of them and fetches nothing\n"
            "  --research preview   see the search queries forge would send to public sources "
            "for this (it sends nothing); --research public sends them once you approve\n"
            "  --sample DIR   a disposable sample of the real thing, such as an export as CSV "
            "(no credentials, no private content)\n"
            "  --plan FILE    an investigation plan: beliefs, alternatives and checks\n"
            "  --ask          have the lead draft that plan (one read-only session, up to "
            f"${planning.MAX_USD:.2f})",
        )
    if sample is not None:
        try:
            experiment.files_of(sample)
        except experiment.SampleError as exc:
            return Outcome("refused", str(exc))
    searched: dict[str, Any] | None = None
    copies: dict[str, bytes] | None = None
    capture: dict[str, Any] | None = None
    try:
        if docs is not None:
            copies = research.read(docs)
        if replay is not None:
            capture = public.load(replay)
    except (research.CollectionError, public.Refused) as exc:
        return Outcome("refused", str(exc))
    taken = copies is not None and any(place.startswith(public.PREFIX) for place in copies)
    if taken and (web or replay is not None):
        return Outcome(
            "refused",
            f"The documents hold a folder named {public.PREFIX.rstrip('/')}, which is where "
            "fetched pages are listed: rename it, so that the two cannot be mixed up.",
        )
    if web == "public":
        capture = public.gather(
            queries,
            transport=transport,
            max_sources=int(bounds.get("max_sources", public.MAX_SOURCES)),
            seconds=float(bounds.get("seconds", public.SECONDS)),
            say=tell,
            basis="topic" if topic.strip() else "approved request",
            subject=public.subject(topic.strip() or problem),
        )
        # The pages are kept as they came, so that the report can be made again
        # without the network and every quote can be looked up.
        public.save(capture, out / "captures" / _ident(problem, out / "captures"))
        tell(public.summary(capture))
    if capture is not None:
        copies = {
            **(copies or {}),
            **{public.PREFIX + name: data for name, data in capture["files"].items()},
        }
    if copies is not None:
        name = " and ".join(
            [*([docs.name] if docs is not None else []), *(["public research"] if capture else [])]
        )
        try:
            searched = research.search_files(found.asks, copies, name)
        except research.CollectionError as exc:
            return Outcome("refused", str(exc))
        public.label(searched, capture)
        tell(research.summary(searched))
    covered: list[dict[str, Any]] | None = None
    first: tuple[str, dict[str, Any]] | None = None
    if plan is None and sample is not None:
        plan = planning.from_sample(problem, sample)
        source = "the built-in kit for this kind of sample"
    if plan is None:
        # No kit knows this: the plan is drafted from what is in hand.
        surveyed = None
        if sample is not None:
            try:
                first = experiment.first(draft.SURVEY, sample, time_limit)
            except experiment.SampleError as exc:
                return Outcome("refused", str(exc))
            surveyed = first[1]["measure"] if first[1]["status"] == "observed" else {"tables": []}
        plan, covered = draft.from_goal(problem, found.asks, searched, surveyed)
        at_hand = (
            ("the documents", docs is not None),
            ("public pages", capture is not None),
            ("the sample", sample is not None),
        )
        used = [w for w, there in at_hand if there]
        source = "generated from the request" + "".join(
            f"{' and' if w is used[-1] else ','} {w}" for w in used
        )
    elif searched is not None:
        covered = draft.coverage(found.asks, searched, None)
    try:
        checked = planning.validate(plan)
    except planning.PlanError as exc:
        return Outcome(
            "refused",
            "The investigation plan cannot run, and nothing was run:\n"
            + "\n".join(f"  - {p}" for p in exc.problems),
        )
    # A quote is what the source says only when it is in the copy, word for word.
    place = {s["id"]: s["file"] for s in checked["sources"]}
    citations = {
        a["id"]: research.locate(copies, place.get(a["cites"], ""), a["quote"])
        for a in checked["assumptions"]
        if a.get("cites")
    }
    context = {"research": searched, "asks": covered, "citations": citations}
    told: set[str] = set()

    def each(checks: list[dict[str, Any]], rows: list[dict[str, Any]]) -> None:
        tell(f"[{len(rows)}] {experiment.progress(rows[-1])}")
        for change in compare.analyse(checked, checks, rows, context)["changed"]:
            # A prediction that failed is news at once, and once. A first choice
            # is only dropped at the end, when every look has been taken.
            if change["kind"] == "prediction" and change["check"] not in told:
                told.add(change["check"])
                tell(f"    → changes the plan: {change['text']}")

    began = time.time()
    try:
        checks, rows, snapshot = experiment.run(
            checked, sample, max_checks=max_checks, time_limit=time_limit, each=each, seen=first
        )
    except experiment.SampleError as exc:
        return Outcome("refused", str(exc))
    trials: list[dict[str, Any]] = []
    iteration: dict[str, Any] | None = None
    if iterate:
        iteration = rounds.idle(
            "There are no tables that a follow-up check could compare options in, so the "
            "first pass is all there is."
        )
    if experiments and sample is not None and snapshot and not compare.listing(checks):
        try:
            files = experiment.snapshot(sample)
        except experiment.SampleError:
            files = {}
        # Only on the very files the checks looked at.
        if files and experiment._digest(files) == snapshot["fingerprint"]:
            prior = [r["measure"] for r in rows if r["status"] == "observed" and r.get("measure")]
            try:
                trials = lab.run(found.asks, files, prior, say=tell)
            except recipe.DraftLimit as exc:
                return Outcome("refused", str(exc))
            if iterate:
                # One limit on work for the whole investigation: the rounds
                # draw on what the table checks and the experiments left.
                spent = sum(1 for r in rows if r.get("ran")) + len(trials)
                iteration = rounds.run(
                    found.asks,
                    files,
                    checks,
                    rows,
                    trials,
                    rounds=max_rounds,
                    seconds=iterate_seconds,
                    checks_left=max(0, max_checks - spent),
                    max_checks=max_checks,
                    say=tell,
                )
    context["experiments"] = trials
    if iteration is not None:
        context["iteration"] = iteration
    analysis = compare.analyse(checked, checks, rows, context)
    for change in analysis["changed"]:
        if change["kind"] == "iteration":
            tell(f"    → changes the plan: {change['text']}")
    for change in analysis["changed"]:
        if change["kind"] == "course":
            tell(f"    → changes the plan: {change['text']}")
    out.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "id": _ident(checked["problem"], out),
        "at": began,
        "created": now_iso(began),
        "problem": checked["problem"],
        "triage": {"needed": found.needed, "reasons": found.reasons},
        "plan_source": source,
        "cost_usd": cost,
        "limits": {"max_checks": max_checks, "time_limit": time_limit},
        "sample": {"name": sample.name, **snapshot} if sample and snapshot else None,
        "plan": checked,
        "checks": checks,
        "observations": rows,
        "research": searched,
        "public": public.manifest(capture) if capture else None,
        "asks": covered,
        "citations": citations,
        "experiments": trials,
        "analysis": analysis,
    }
    if iteration is not None:
        record["iteration"] = iteration
    record["handoff"] = report.handoff(record)
    text = report.render(record)
    path = report.save(out, record, text)
    return Outcome("report", text, record, path)
