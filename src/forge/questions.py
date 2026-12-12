"""A question for the human, with answers they can pick.

forge stops for the human in two ways. An agent asks (``forge park``): it
gives two to four complete answers, and may say which it would pick and why.
Or forge itself stops a bead (over its budget, sessions that keep failing, a
review that did not run): then the answers are the things that can be done
about it.

The app shows the answers as buttons and Telegram lists them by number. An
answer is one of a few outcomes, so picking it does something: ``fix`` sends
the bead to the coder with the answer in its brief, ``accept`` merges the work
as it is, ``review`` runs the review again, ``drop`` closes the bead,
``promote`` moves it up a tier first, ``budget`` allows it more money first.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from forge.api import Project, Result
from forge.beads import META_BRANCH, Bead
from forge.states import next_tier

MIN_ANSWERS, MAX_ANSWERS = 2, 4
OUTCOMES = ("fix", "accept", "review", "drop", "promote", "budget")
HINT = (
    "Give the answers the person can choose between, so they can click one:\n"
    '  forge park "<the question>" --option "<a complete answer>" --option "<another>" '
    '--pick 1 --because "<why you would pick it>"\n'
    f"{MIN_ANSWERS} to {MAX_ANSWERS} answers, each an instruction you could act on as it is. "
    "If no fixed set of answers exists (you are reporting that something cannot be done), "
    "add --open instead."
)


@dataclass
class Answer:
    label: str  # what the button says
    outcome: str = "fix"
    text: str = ""  # what is recorded as the decision; the label when empty
    detail: str = ""  # one line on what picking it does

    def words(self) -> str:
        return self.text or self.label


def check(options: list[str], pick: int) -> str:
    """Why these answers cannot be used ("" when they can)."""
    clean = [o.strip() for o in options if o.strip()]
    if len(clean) != len(options):
        return "An --option is empty."
    if not MIN_ANSWERS <= len(clean) <= MAX_ANSWERS:
        return f"Give {MIN_ANSWERS} to {MAX_ANSWERS} answers with --option (got {len(clean)})."
    if len({o.lower() for o in clean}) != len(clean):
        return "Two answers are the same."
    if not 0 <= pick <= len(clean):
        return f"--pick is the number of one of the answers, 1 to {len(clean)}."
    return ""


def save(
    project: Project,
    bead_id: str,
    *,
    question: str,
    by: str,
    options: list[str],
    pick: int = 0,
    because: str = "",
) -> None:
    """Keep an agent's question with the bead until it is answered."""
    project.store.set_bead_state(
        bead_id,
        question={
            "text": question.strip(),
            "by": by,
            "options": [o.strip() for o in options],
            "pick": pick,
            "because": because.strip(),
        },
    )


def clear(project: Project, bead_id: str) -> None:
    if project.store.bead_state(bead_id).get("question"):
        project.store.set_bead_state(bead_id, question=None)


def _stops(why: str, *, has_work: bool, tier: str, per_bead: float) -> list[Answer]:
    """The answers for a bead forge stopped by itself, from its reason."""
    low = why.lower()
    accept = Answer(
        "Accept the work as it is", "accept", detail="The work that is there is merged unchanged."
    )
    drop = Answer("Drop this bead", "drop", detail="The bead is closed and nothing is merged.")
    again = Answer("Try again", "fix", "Try again.", "A coder starts on it again.")
    up = next_tier(tier)
    stronger = (
        [
            Answer(
                "Try again on a stronger model",
                "promote",
                "Try again on a stronger model.",
                f"The bead moves from the {tier} tier to {up}, and a coder starts again.",
            )
        ]
        if up
        else []
    )
    if "budget:" in low:
        more = f"${per_bead:.2f}".rstrip("0").rstrip(".") if per_bead else "more"
        return [
            Answer(
                f"Allow {more} more for this bead",
                "budget",
                "Go on; the budget for this bead is raised.",
                "Work continues where it stopped.",
            ),
            *([accept] if has_work else []),
            drop,
        ]
    if "possible secret" in low:
        return [
            Answer(
                "Send it back to remove the secret",
                "fix",
                "Remove the secret from the change and from its history, then hand off again.",
                "A coder takes the secret out. Nothing was pushed.",
            ),
            drop,
        ]
    if "sessions in a row failed" in low or "sessions ended without" in low:
        return [again, *stronger, *([accept] if has_work else []), drop]
    if "review not run" in low or "judge did not rule" in low:
        return [
            Answer("Run the review again", "review", "Run the review again.", "A reviewer looks."),
            *([accept] if has_work else []),
            drop,
        ]
    if "the merge failed" in low or "cannot merge" in low:
        return [
            Answer(
                "Send it back to the coder",
                "fix",
                f"The merge did not work ({why.strip()}). Bring the branch into a state that "
                "merges, then hand off again.",
                "A coder repairs the branch and hands it off again.",
            ),
            drop,
        ]
    if "pull request was closed" in low:
        return [
            Answer(
                "Send it back to the coder",
                "fix",
                "The pull request was closed without merging. Rework it and hand off again.",
                "A coder reworks it.",
            ),
            drop,
        ]
    return []


def for_bead(project: Project, bead: Bead, kind: str, why: str) -> dict[str, Any]:
    """The answers for one waiting bead: ``{"options", "pick", "because", "by_forge"}``.

    ``kind`` is the inbox kind (``parked`` or ``spec-question``) and ``why`` its
    last note. An empty option list means only the person's own words will do.
    """
    cfg = project.cfg
    state = project.store.bead_state(bead.id)
    has_work = bool(bead.metadata.get(META_BRANCH))
    saved = state.get("question") if isinstance(state.get("question"), dict) else None
    if kind == "parked" and saved and str(saved.get("text") or "") in why:
        answers = [Answer(str(o)) for o in saved.get("options") or []]
        for a in answers:
            a.detail = f"{cfg.agents.coder} continues with this answer."
        return {
            "options": [asdict(a) for a in answers],
            "pick": int(saved.get("pick") or 0),
            "because": str(saved.get("because") or ""),
            "by_forge": False,
        }
    if kind == "spec-question":
        answers = [
            Answer(
                "Fix it as the reviewer says",
                "fix",
                "Fix it as the reviewer says.",
                f"{cfg.agents.coder} changes the work; it is reviewed again.",
            ),
            Answer(
                "Accept the work as it is",
                "accept",
                "Accept the work as it is.",
                "The work is merged unchanged.",
            ),
        ]
        return {"options": [asdict(a) for a in answers], "pick": 0, "because": "", "by_forge": True}
    from forge import actions

    answers = (
        _stops(
            why,
            has_work=has_work,
            tier=actions.tier_of(bead),
            per_bead=cfg.spend.per_bead_usd,
        )
        if kind == "parked" and "Parked by forge" in why
        else []
    )
    return {
        "options": [asdict(a) for a in answers],
        "pick": 0,
        "because": "",
        "by_forge": "Parked by forge" in why,
    }


def parked_why(project: Project, bead: Bead) -> str:
    """Why a parked bead waits: its last "Parked by" note. An agent's question
    of several lines is one note of several lines, and one of them may itself
    quote a "Parked by" note; the saved question says which note it is and
    gives the rest, so that it is shown whole and its answers are found."""
    found = [line.strip() for line in bead.notes.splitlines() if "Parked by" in line]
    saved = project.store.bead_state(bead.id).get("question")
    text = str(saved.get("text") or "") if isinstance(saved, dict) else ""
    first = text.splitlines()[0].strip() if text.strip() else ""
    if first:
        # A question is saved only while it waits (an answer clears it), so the
        # bead waits on it: its note is the last one that ends with its first line.
        asked = [line for line in found if line.endswith(first)]
        if asked:
            return asked[-1][: len(asked[-1]) - len(first)] + text
    return found[-1] if found else "Parked."


def waiting(project: Project, bead_id: str) -> tuple[Bead, str, str] | None:
    """(bead, inbox kind, why) when ``bead_id`` waits for an answer."""
    from forge import inbox

    for item in inbox.collect(project):
        if item.bead == bead_id and item.kind in ("parked", "spec-question"):
            return project.tracker.show(bead_id), item.kind, item.why
    return None


def answer(project: Project, bead_id: str, number: int, *, via: str = "") -> Result:
    """Pick answer ``number`` (from 1) of the question ``bead_id`` waits on."""
    from forge import actions

    found = waiting(project, bead_id)
    if found is None:
        return Result.fail(f"{bead_id} is not waiting for an answer.", 2)
    bead, kind, why = found
    options = for_bead(project, bead, kind, why)["options"]
    if not 1 <= number <= len(options):
        return Result.fail(
            f"{bead_id} has {len(options)} answer(s) to pick from; {number} is not one.", 2
        )
    picked = Answer(**options[number - 1])
    words = picked.words()
    if picked.outcome == "drop":
        return actions.drop(project, bead_id, f"picked: {picked.label}", via=via)
    if picked.outcome == "promote":
        tier = actions.promote(project, bead, f"{project.cfg.project.human} asked for it")
        if tier is None:
            return Result.fail(f"{bead_id} is already on the highest tier.", 2)
    outcome = picked.outcome if picked.outcome in ("accept", "review") else "fix"
    if picked.outcome == "budget":
        state = project.store.bead_state(bead_id)
        extra = float(state.get("budget_extra") or 0.0) + project.cfg.spend.per_bead_usd
        project.store.set_bead_state(bead_id, budget_extra=round(extra, 4))
        # Work goes on where it was stopped. A bead that was waiting for its
        # review goes back to the reviewer: on a real run the money ran out
        # between the handoff and the review, and "go on" would otherwise have
        # paid a coder session for a bead with nothing left to code.
        if _stopped_in(project, bead_id) in ("review", "judge", "rebased"):
            outcome = "review"
    return actions.decide(
        project, bead_id, words, outcome=outcome, via=via, budget_only=picked.outcome == "budget"
    )


def _stopped_in(project: Project, bead_id: str) -> str:
    """The state a bead was in when it was last parked ("" when unknown)."""
    was = ""
    for event in project.store.events():
        if (
            event.get("type") == "state_changed"
            and event.get("bead") == bead_id
            and event.get("action") == "park"
        ):
            was = str(event.get("source") or "")
    return was


def numbered(options: list[dict[str, Any]], pick: int = 0, because: str = "") -> str:
    """The answers as numbered lines, for a text message."""
    lines = []
    for i, option in enumerate(options, 1):
        mark = "  (suggested" + (f": {because}" if because else "") + ")" if i == pick else ""
        lines.append(f"{i}. {option['label']}{mark}")
    return "\n".join(lines)
