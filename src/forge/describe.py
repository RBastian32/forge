"""What happened, said in plain words.

One place turns a record of the event stream into a sentence a person can
read without knowing forge's state names. The app's activity list and a
bead's history use it.
"""

from __future__ import annotations

from typing import Any

from forge.config import Config

LIMIT = 220


def clip(text: Any, limit: int = LIMIT) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _why(event: dict[str, Any], lead: str = ": ") -> str:
    reason = clip(event.get("reason"))
    return f"{lead}{reason}" if reason else ""


def _moved(event: dict[str, Any], cfg: Config | None) -> str:
    coder = cfg.agents.coder if cfg else "the coder"
    reviewer = cfg.agents.reviewer if cfg else "the reviewer"
    human = cfg.project.human if cfg else "you"
    action = str(event.get("action") or "")
    rnd = event.get("round")
    by = str(event.get("by") or "")
    asker = {"coder": coder, "tester": cfg.agents.tester if cfg else "the tester"}.get(by, by)
    if action == "claim":
        return f"{coder} started on it"
    if action == "handoff":
        if event.get("target") == "rebased":
            return f"{coder} rebased it"
        return f"{coder} handed it off for review" + (f" (round {rnd})" if rnd else "")
    if action == "handoff-gate-only":
        return "its checks passed; no model review was needed"
    if action == "to-judge":
        return f"{reviewer} proposed a blocking finding; the judge rules on it"
    if action == "pass":
        return "passed review" + (f" in round {rnd}" if rnd else "")
    if action == "return":
        return f"sent back to {coder}" + _why(event)
    if action == "escalate":
        return f"a question for {human}" + _why(event)
    if action == "park":
        who = "forge stopped it" if by == "forge" else f"{asker or 'an agent'} stopped to ask"
        return who + _why(event)
    if action == "block":
        return "waiting: the main branch fails its checks" + _why(event)
    if action == "resume":
        return f"{coder} continues" + _why(event)
    if action == "rereview":
        return "the review runs again"
    if action == "need-rebase":
        return "its branch no longer merges; it is being rebased"
    if action in ("merged", "pr-merged"):
        return "merged"
    if action == "done":
        return f"looked over by {human}"
    if action == "drop":
        return f"dropped by {human}" + _why(event)
    if action in ("decide-fix", "decide-accept"):
        return f"{human} answered" + _why(event)
    if action == "plan-request":
        return "planning asked for"
    if action == "plan-submitted":
        return f"its plan waits for {human}"
    if action == "plan-approved":
        return f"{human} approved the plan"
    if action == "plan-single":
        return "the planner keeps it as one bead"
    if action == "integrate":
        return "all its pieces are merged; the whole is reviewed"
    return f"{event.get('source') or 'new'} → {event.get('target') or '?'}" + _why(event)


def plain(event: dict[str, Any], cfg: Config | None = None) -> str:
    """One sentence for one event."""
    kind = event.get("type")
    if kind == "state_changed":
        return _moved(event, cfg)
    if kind == "merge":
        return "merged into the main branch"
    if kind == "push":
        return "pushed to GitHub" if event.get("ok", True) else "the push to GitHub failed"
    if kind == "finding":
        return f"finding {event.get('id')} [{event.get('severity')}]: {clip(event.get('title'))}"
    if kind == "ruling":
        ruling = str(event.get("ruling") or "").replace("_", " ")
        return f"{event.get('id')} ruled: {ruling}"
    if kind == "repro":
        base = f" (on the base: {event['base']})" if event.get("base") else ""
        return f"the test for {event.get('id')} {event.get('here')}{base}"
    if kind == "repro_round":
        failing = event.get("failing")
        return (
            f"{failing} proving test(s) still fail"
            if failing
            else "the proving tests pass: the round is over"
        )
    if kind == "tests_written":
        return f"tests written first, {len(event.get('files') or [])} file(s)"
    if kind == "promotion":
        return f"moved up from the {event.get('source')} tier to {event.get('target')}"
    if kind == "rate_limit":
        return f"{event.get('provider') or 'a provider'} hit a usage limit"
    if kind == "decision":
        return f"decision ({event.get('outcome')}): {clip(event.get('text'))}"
    if kind == "dropped":
        return "dropped" + (f": {clip(event.get('text'))}" if event.get("text") else "")
    if kind == "gate":
        verdict = "passed" if event.get("passed") else "failed"
        return f"the checks {verdict} ({event.get('seconds', '?')} s)"
    return clip(event.get("text")) or str(kind or "")
