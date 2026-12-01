"""The lead: answers what would otherwise wait for the human.

A run stops for a person in a handful of ways: an agent asks about the spec, a
review cannot be settled, sessions keep failing, a bead runs out of budget, or
a reviewer files a follow-up. On the first real project all of these happened
about twenty times in an afternoon, and none was a decision about the product:
the answers were in the plan, the reference documents, or plain sense. An
assistant session answered them by hand, and when it was not watching, the run
stood still.

The lead is that seat, started by forge. For each stop it gets the question,
the bead and the project's plan, and returns one decision. forge applies it
through the same functions the human's commands use. What the lead may not
settle (what the product should do, anything on real hardware, a secret,
spending beyond one raise, a bead that keeps stopping) it passes on, with its
reason, and the bead waits for the human as before.

Everything it decides is kept (``forge decisions``) and can be reversed by the
human with ``forge decide``.

The lead is optional. ``forge lead off`` hands every stop back to the human,
``forge lead on`` gives them to the lead again; both take effect on a running
``forge run`` at once. Somebody at their desk who wants to make the calls
turns it off; somebody who wants the work done while they do something else
leaves it on.
"""

from __future__ import annotations

import argparse
import hashlib
import time
from dataclasses import dataclass
from typing import Any

from forge.api import Project, Result
from forge.beads import LABEL_FOLLOW_UP, Bead
from forge.config import Config
from forge.records import append_jsonl, read_json, read_jsonl, write_json_atomic
from forge.states import NEW, state_of

LABEL_DISCOVERED = "forge:discovered"
DECISIONS = ("pick", "answer", "accept", "review", "fix", "close", "escalate")

LEAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["decision", "reason"],
    "properties": {
        "decision": {"type": "string", "enum": list(DECISIONS)},
        "choice": {"type": "integer", "description": "for pick: the number of the answer, from 1"},
        "text": {
            "type": "string",
            "description": "for answer: the instruction to the agent; for close: why",
        },
        "reason": {"type": "string", "description": "one or two sentences: why this decision"},
    },
}


@dataclass
class Stop:
    """One thing that waits for somebody."""

    kind: str  # "question", "stopped" (by forge), "review" (a spec question) or "follow-up"
    why: str
    options: list[dict[str, Any]]
    pick: int = 0
    because: str = ""
    seq: int = 0  # which stop of this bead it is (forge's reasons repeat word for word)

    def key(self) -> str:
        """Names this one stop, so that a stop passed to the human is not asked
        again. A bead that stops again, even with the same words, is a new
        stop. A follow-up is one stop for as long as it waits, whatever its
        title is changed to."""
        if self.kind == "follow-up":
            return "follow-up"
        return hashlib.sha1(f"{self.kind}:{self.seq}:{self.why}".encode()).hexdigest()[:12]


def is_on(cfg: Config) -> bool:
    """Whether the lead decides now: ``forge lead on|off`` when it was used,
    otherwise ``[lead] enabled`` in forge.toml."""
    saved = read_json(cfg.state_dir / "lead-mode.json")
    if isinstance(saved, dict) and isinstance(saved.get("on"), bool):
        return bool(saved["on"])
    return cfg.lead.enabled


def switch(project: Project, on: bool) -> None:
    write_json_atomic(
        project.cfg.state_dir / "lead-mode.json",
        {"on": on, "since": time.strftime("%Y-%m-%dT%H:%M:%S%z")},
    )
    project.store.event("lead_mode", on=on)
    project.store.wake()


def _last_line(notes: str, marker: str) -> str:
    found = [line.strip() for line in notes.splitlines() if marker in line]
    return found[-1] if found else ""


def stop_of(project: Project, bead: Bead) -> Stop | None:
    """What ``bead`` waits on a person for, or None."""
    from forge import questions

    state = state_of(bead)
    if state == "parked":
        why = questions.parked_why(project, bead)
        found = questions.for_bead(project, bead, "parked", why)
        kind = "stopped" if found["by_forge"] else "question"
        seq = sum(1 for line in bead.notes.splitlines() if "Parked by" in line)
        return Stop(kind, why, found["options"], found["pick"], found["because"], seq)
    if state == "escalated":
        why = _last_line(bead.notes, "Escalated to") or "A question about the spec."
        found = questions.for_bead(project, bead, "spec-question", why)
        seq = sum(1 for line in bead.notes.splitlines() if "Escalated to" in line)
        return Stop("review", why, found["options"], seq=seq)
    if (
        state == NEW
        and not bead.assignee
        and bead.status == "open"
        and (LABEL_FOLLOW_UP in bead.labels or LABEL_DISCOVERED in bead.labels)
    ):
        return Stop("follow-up", bead.title, [])
    return None


def must_pass(project: Project, bead: Bead, stop: Stop) -> str:
    """Why this stop goes to the person whatever a model says ("" when the lead
    may decide it). These are checked before a lead session is started and
    again before its decision is applied."""
    cfg = project.cfg
    low = stop.why.lower()
    if bead.is_epic:
        return "an epic and its plan are yours to steer"
    if stop.kind == "stopped" and "possible secret" in low:
        return "a possible secret in the change is yours to look at"
    if stop.kind == "stopped" and not stop.options:
        # forge stopped it for a reason that `forge decide` is not the remedy
        # for (a spec that fails its check, a plan that was not made).
        return "forge stopped this bead and no answer is on offer: " + stop.why[:160]
    count = int((project.store.bead_state(bead.id).get("lead") or {}).get("count") or 0)
    if count >= cfg.lead.max_per_bead:
        return (
            f"{cfg.agents.lead} has already decided {count} times on this bead; "
            "a bead that keeps stopping needs a person."
        )
    return ""


def triage(project: Project, bead: Bead) -> tuple[Stop | None, str]:
    """What to do about ``bead`` now. ``(None, "")``: nothing for the lead (it is
    off, nothing waits, or this stop was already passed on). ``(stop, "")``: a
    lead session should decide it. ``(stop, why)``: it goes to the person
    without a session. Reads only; nothing is written here."""
    cfg = project.cfg
    if not is_on(cfg):
        return None, ""
    stop = stop_of(project, bead)
    if stop is None or (stop.kind == "follow-up" and not cfg.lead.follow_ups):
        return None, ""
    saved = project.store.bead_state(bead.id).get("lead") or {}
    if saved.get("passed") == stop.key():
        return None, ""
    return stop, must_pass(project, bead, stop)


def wanted(project: Project, bead: Bead) -> Stop | None:
    """The stop a lead session should decide now, or None."""
    stop, why = triage(project, bead)
    return stop if stop is not None and not why else None


def _log(project: Project, bead: Bead, stop: Stop, decision: str, text: str, reason: str) -> None:
    row = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "bead": bead.id,
        "title": bead.title,
        "kind": stop.kind,
        "asked": stop.why,
        "decision": decision,
        "text": text,
        "reason": reason,
    }
    append_jsonl(project.cfg.state_dir / "lead.jsonl", row)
    project.store.event(
        "lead", bead=bead.id, kind=stop.kind, decision=decision, text=text or None, reason=reason
    )


def mark(project: Project, bead_id: str, **marks: Any) -> None:
    """Remember something about a bead's stops (``held``, ``announced``)."""
    saved = dict(project.store.bead_state(bead_id).get("lead") or {})
    saved.update(marks)
    project.store.set_bead_state(bead_id, lead=saved)


def _count(project: Project, bead: Bead, **more: Any) -> None:
    saved = dict(project.store.bead_state(bead.id).get("lead") or {})
    saved["count"] = int(saved.get("count") or 0) + 1
    saved.update(more)
    project.store.set_bead_state(bead.id, lead=saved)


def escalate(project: Project, bead: Bead, stop: Stop, reason: str) -> str:
    """Pass a stop on to the human: it is not asked of the lead again."""
    saved = dict(project.store.bead_state(bead.id).get("lead") or {})
    saved.update(passed=stop.key(), passed_reason=reason)
    project.store.set_bead_state(bead.id, lead=saved)
    _log(project, bead, stop, "escalate", "", reason)
    return f"passed to {project.cfg.project.human}: {reason}"


def leave_to_human(project: Project, bead_id: str) -> None:
    """The person stopped this bead by hand (to overrule a decision, or to say
    something): the stop is theirs, and the lead does not answer it. Nothing
    is listed, because nothing was decided."""
    stop = stop_of(project, project.tracker.show(bead_id))
    if stop is None:
        return
    saved = dict(project.store.bead_state(bead_id).get("lead") or {})
    saved.update(passed=stop.key(), passed_reason="stopped by the person")
    project.store.set_bead_state(bead_id, lead=saved)


def apply(project: Project, bead: Bead, stop: Stop, data: dict[str, Any]) -> str:
    """Carry out the lead's decision. Returns one line for the log.

    A decision that does not fit the stop, or that the lead may not make, is
    passed to the human with the reason: the lead never acts on a guess about
    what it meant.
    """
    from forge import actions, questions, review

    cfg = project.cfg
    name = cfg.agents.lead
    via = f"{name}, for {cfg.project.human}"
    decision = str(data.get("decision") or "")
    text = " ".join(str(data.get("text") or "").split())
    reason = " ".join(str(data.get("reason") or "").split())
    refused = must_pass(project, bead, stop)
    if refused:
        return escalate(project, bead, stop, refused)
    if decision == "escalate" or decision not in DECISIONS:
        return escalate(project, bead, stop, reason or "the lead gave no usable decision")

    if stop.kind == "follow-up":
        if decision not in ("fix", "close"):
            return escalate(project, bead, stop, f"'{decision}' is not a decision on a follow-up")
        out = review.decide_follow_up(
            project, bead.id, fix=decision == "fix", why=text or reason, via=via
        )
        if not out.ok:
            return escalate(project, bead, stop, out.message)
        _log(project, bead, stop, decision, text, reason)
        _count(project, bead)
        return f"follow-up: {decision} ({reason})"

    if decision == "pick":
        choice = data.get("choice")
        if isinstance(choice, bool) or not isinstance(choice, int):
            return escalate(project, bead, stop, "the lead's pick is not a number")
        if not 1 <= choice <= len(stop.options):
            return escalate(project, bead, stop, "the lead picked an answer that is not offered")
        picked = stop.options[choice - 1]
        if picked.get("outcome") == "drop":
            return escalate(project, bead, stop, "dropping a bead is the person's call: " + reason)
        if picked.get("outcome") == "budget":
            spent = project.store.bead_state(bead.id).get("lead") or {}
            if not cfg.lead.may_raise_budget or spent.get("raised"):
                return escalate(project, bead, stop, "more money for this bead a second time")
            out = questions.answer(project, bead.id, choice, via=via)
            if out.ok:
                _log(project, bead, stop, "pick", str(picked.get("label")), reason)
                _count(project, bead, raised=True)
                return f"picked: {picked.get('label')}"
            return escalate(project, bead, stop, out.message)
        out = questions.answer(project, bead.id, choice, via=via)
        shown = str(picked.get("label"))
    elif decision == "answer":
        if not text:
            return escalate(project, bead, stop, "the lead answered with no text")
        out = actions.decide(project, bead.id, text, outcome="fix", via=via)
        shown = text
    elif decision in ("accept", "review"):
        out = actions.decide(project, bead.id, text or reason, outcome=decision, via=via)
        shown = decision
    else:
        return escalate(project, bead, stop, f"'{decision}' is not a decision on a stopped bead")
    if not out.ok:
        return escalate(project, bead, stop, out.message)
    _log(project, bead, stop, decision, shown, reason)
    _count(project, bead)
    return f"{decision}: {shown[:120]}"


# ---- what the brief shows -------------------------------------------------------------


def brief_lines(project: Project, bead: Bead, stop: Stop) -> list[str]:
    """The stop itself, for the lead's brief."""
    from forge import questions

    lines = ["", "## What waits for a decision", ""]
    if stop.kind == "follow-up":
        lines += [
            "A follow-up was filed while other work was done. It is not assigned to anyone. "
            "Decide whether it is worth fixing now (`fix`) or not (`close`, with the reason in "
            "`text`). `escalate` leaves it for the person.",
        ]
    else:
        said = {
            "question": "An agent stopped and asks:",
            "stopped": "forge stopped this bead:",
            "review": "The review and the spec disagree, and the judge passed it on:",
        }[stop.kind]
        lines += [said, "", f"> {stop.why}"]
        if stop.options:
            lines += [
                "",
                "The answers on offer (`pick` one by its number, or `answer` in your own words):",
                "",
                questions.numbered(stop.options, stop.pick, stop.because),
            ]
            for number, option in enumerate(stop.options, 1):
                if option.get("detail"):
                    lines.append(f"   ({number}: {option['detail']})")
        else:
            lines += ["", "No answers are on offer: `answer` in your own words, or `escalate`."]
    earlier = [r for r in decisions(project) if r.get("bead") == bead.id]
    if earlier:
        lines += ["", "You have decided on this bead before:", ""]
        lines += [f"- {r['decision']}: {r.get('text') or r.get('reason')}" for r in earlier[-4:]]
    return lines


# ---- the list the person reads --------------------------------------------------------


def decisions(project: Project) -> list[dict[str, Any]]:
    return list(read_jsonl(project.cfg.state_dir / "lead.jsonl"))


def render(rows: list[dict[str, Any]], human: str) -> str:
    if not rows:
        return "The lead has decided nothing yet."
    lines = []
    for r in rows:
        stamp = str(r.get("ts") or "").replace("T", " ")[:16]
        passed = r.get("decision") == "escalate"
        head = f"{stamp}  {r.get('bead')}  {r.get('title', '')}"
        lines.append(head.rstrip())
        lines.append(f"    asked:   {' '.join(str(r.get('asked') or '').split())[:300]}")
        if passed:
            lines.append(f"    passed to {human}: {r.get('reason')}")
        else:
            what = r.get("text") or ""
            lines.append(f"    decided: {r.get('decision')}" + (f": {what}" if what else ""))
            lines.append(f"    why:     {r.get('reason')}")
    return "\n".join(lines)


# ---- reading the specs before the work starts -------------------------------------------

CHECK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["problems"],
    "properties": {
        "problems": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["bead", "problem", "fix"],
                "properties": {
                    "bead": {"type": "string"},
                    "problem": {"type": "string"},
                    "fix": {"type": "string", "description": "the corrected wording or value"},
                },
            },
        }
    },
}

CHECK_PROMPT = """\
You are the lead of the project {name}. Below are the specifications of the beads (small tasks) \
that are waiting to be built. A tester will write tests from each one and a coder will make them \
pass; neither can ask the author. On earlier work, most stops came from the specifications \
themselves, not from the code.

Read each specification against what is written in {listed} and against the other beads, and \
report only what would make a careful tester stop and ask, or build the wrong thing:

- a number, name, size or formula that contradicts the reference documents or another bead;
- arithmetic that does not add up;
- two acceptance criteria that cannot both hold;
- a criterion whose scope is unclear ("each example", "all cases") where the readings differ;
- something the bead needs that no bead or file provides.

Do not report style, missing nice-to-haves, or things a competent engineer would settle without \
asking. For each problem give the bead, what is wrong (with where you found the contradicting \
fact), and the corrected wording or value. An empty list is a good answer.

{specs}
"""


def check_specs(project: Project) -> tuple[list[dict[str, Any]], int, float | None]:
    """One lead session reads every bead that has not started yet against the
    plan. Returns (the problems, how many beads were read, the cost)."""
    from forge import bench

    cfg = project.cfg
    waiting = [
        bead
        for bead in project.tracker.list()
        if bead.status == "open" and state_of(bead) == NEW and not bead.is_epic
    ]
    if not waiting:
        return [], 0, None
    specs = "\n\n".join(f"# Bead {bead.id}\n\n{bead.spec()}" for bead in waiting)
    listed = ", ".join(f"`{path}`" for path in cfg.lead.read_first) or "the repository"
    data, cost = bench.ask(
        cfg,
        cfg.routing.lead,
        "lead",
        CHECK_PROMPT.format(name=cfg.project.name, listed=listed, specs=specs),
        schema=CHECK_SCHEMA,
        cwd=cfg.primary,
        work=cfg.state_dir / "lead-check",
        name="specs",
        max_turns=60,
        max_usd=3.0,
        timeout=1800,
    )
    found = data.get("problems") if isinstance(data, dict) else None
    if not isinstance(found, list):
        raise RuntimeError("the lead session gave no usable answer")
    known = {bead.id for bead in waiting}
    problems = [
        p
        for p in found
        if isinstance(p, dict) and isinstance(p.get("bead"), str) and p["bead"] in known
    ]
    return problems, len(waiting), cost


def render_check(problems: list[dict[str, Any]], read: int, cost: float | None) -> str:
    spent = f" (${cost:.2f} est.)" if cost else ""
    if not read:
        return "No bead is waiting to start, so there is nothing to read."
    if not problems:
        return f"Read {read} bead(s){spent}: nothing that would make an agent stop."
    lines = [f"Read {read} bead(s){spent}: {len(problems)} thing(s) to put right first.", ""]
    for p in problems:
        lines.append(f"{p['bead']}: {' '.join(str(p.get('problem') or '').split())}")
        lines.append(f"    fix: {' '.join(str(p.get('fix') or '').split())}")
    return "\n".join(lines)


def register(add: Any) -> None:
    def mode(args: argparse.Namespace) -> Result:
        from forge import cli

        project = cli._project(args)
        cfg = project.cfg
        human = cfg.project.human
        if args.action in ("on", "off"):
            cli._human_only(args, f"lead {args.action}")
            switch(project, args.action == "on")
        elif args.action == "check":
            cli._human_only(args, "lead check")
            try:
                problems, read, cost = check_specs(project)
            except RuntimeError as exc:
                return Result.fail(f"The specs were not checked: {exc}.", 1)
            return Result(
                True, render_check(problems, read, cost), data={"problems": problems, "read": read}
            )
        on = is_on(cfg)
        rows = decisions(project)
        passed = sum(1 for r in rows if r.get("decision") == "escalate")
        text = (
            f"The lead is on: {cfg.agents.lead} ({cfg.routing.lead.label()}) answers what would "
            f"wait for {human}, and passes on what is theirs to decide. `forge lead off` hands "
            "everything back."
            if on
            else f"The lead is off: every question and follow-up waits for {human}. "
            "`forge lead on` lets the lead answer them."
        )
        if rows:
            text += (
                f"\nSo far: {len(rows) - passed} decided, {passed} passed on (`forge decisions`)."
            )
        return Result(True, text, data={"on": on, "decided": len(rows) - passed, "passed": passed})

    p = add("lead", mode, "Turn the lead on or off, or have it read the waiting specs.")
    p.add_argument(
        "action",
        nargs="?",
        choices=("on", "off", "check"),
        help="on/off: who answers when work stops; check: read the specs of waiting beads "
        "against the plan (one session)",
    )

    def handler(args: argparse.Namespace) -> Result:
        from forge import cli

        project = cli._project(args)
        human = project.cfg.project.human
        rows = decisions(project)
        if args.bead:
            rows = [r for r in rows if r.get("bead") == args.bead]
        if not args.follow:
            shown = rows[-args.last :] if args.last else rows
            passed = sum(1 for r in rows if r.get("decision") == "escalate")
            tail = (
                f"\n\n{len(rows) - passed} decided, {passed} passed to {human}.\n"
                'To overrule one: forge decide <bead> "<what to do instead>" --fix. While the '
                'bead is still being worked on, stop it first: forge park "<why>" --bead <bead> '
                "(the lead leaves a bead you stop to you)."
                if rows
                else ""
            )
            return Result(True, render(shown, human) + tail, data={"decisions": rows})
        seen = 0
        mode_now = "on" if is_on(project.cfg) else "off (`forge lead on` turns it on)"
        print(f"The lead's decisions for {project.cfg.project.name}. The lead is {mode_now}.")
        print("Ctrl-C closes this view.", flush=True)
        try:
            while True:
                rows = decisions(project)
                if args.bead:
                    rows = [r for r in rows if r.get("bead") == args.bead]
                if not seen and args.last:
                    seen = max(0, len(rows) - args.last)
                    print(render(rows[seen:], human), flush=True) if rows[seen:] else None
                    seen = len(rows)
                if len(rows) > seen:
                    print(render(rows[seen:], human), flush=True)
                    seen = len(rows)
                time.sleep(2)
        except KeyboardInterrupt:
            return Result(True, "")

    p = add("decisions", handler, "List what the lead decided for you, and what it passed on.")
    p.add_argument("--bead", help="only this bead")
    p.add_argument("--last", type=int, default=0, help="only the last N")
    p.add_argument("--follow", action="store_true", help="keep printing new ones as they come")
