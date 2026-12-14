"""``forge inbox``: everything that waits for the human, in one list.

These are the approval points of ARCHITECTURE.md ("How an app would connect"):
merges to approve, spec questions, parked beads, plans to review, finished work
to look over and suggested follow-ups. A UI reads ``Result.data["items"]``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from forge import work
from forge.api import Project, Result
from forge.beads import LABEL_BROKEN_MAIN, LABEL_FOLLOW_UP, Bead
from forge.states import NEW, state_of

# The order is the order of urgency.
KINDS: tuple[tuple[str, str], ...] = (
    ("broken-main", "The base branch is broken"),
    ("spec-question", "Spec questions to answer"),
    ("parked", "Parked: needs you"),
    ("plan", "Plans to review"),
    ("merge", "Pull requests to merge"),
    ("verify", "Checks waiting for you"),
    ("merged", "Merged work to look over"),
    ("follow-up", "Suggested follow-ups"),
    ("blocked", "Blocked"),
)
LABEL_DISCOVERED = "forge:discovered"


@dataclass
class Item:
    kind: str
    bead: str
    title: str
    why: str
    command: str
    since: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def _last_line(notes: str, marker: str) -> str:
    found = [line.strip() for line in notes.splitlines() if marker in line]
    return found[-1] if found else ""


def _last_changes(project: Project) -> dict[str, str]:
    out: dict[str, str] = {}
    for event in project.store.events_so_far():
        if event.get("type") == "state_changed" and event.get("bead"):
            out[str(event["bead"])] = str(event.get("ts") or "")
    return out


def collect(project: Project, open_beads: list[Bead] | None = None) -> list[Item]:
    """Everything that waits for the human, most urgent first."""
    from forge import findings, questions, speccheck

    tracker, store = project.tracker, project.store
    changed = _last_changes(project)
    seen: set[str] = set()
    items: list[Item] = []

    def add(kind: str, bead: Bead, why: str, command: str, **extra: Any) -> None:
        if bead.id in seen:
            return
        seen.add(bead.id)
        items.append(
            Item(kind, bead.id, bead.title, why, command, changed.get(bead.id, ""), dict(extra))
        )

    # A caller that has just listed the open beads passes them in.
    open_beads = tracker.list() if open_beads is None else open_beads
    for bead in open_beads:
        if LABEL_BROKEN_MAIN in bead.labels:
            add(
                "broken-main",
                bead,
                "The base branch fails its checks; nothing merges until it is fixed.",
                f"forge show {bead.id}",
            )

    def by_state(state: str) -> list[Bead]:
        return [b for b in open_beads if state_of(b) == state]

    for bead in by_state("verify"):
        meta = bead.metadata
        why = f"{meta[work.PHASE].capitalize()} · {meta[work.CHECK]}"
        if base := meta.get("forge.base"):
            why += f" Test on {base}."
        if meta.get(work.OUTCOME) == "fail":
            why += f" Last attempt failed: {meta[work.EVIDENCE]}"
            why += f' To revise: forge decide {bead.id} "<change>" --fix'
        if reminders := speccheck.look_items(bead.acceptance):
            why += " Also review: " + "; ".join(reminders)
        add("verify", bead, why, f'forge verify {bead.id} "<observation>" [--failed]')
    for bead in by_state("escalated"):
        why = _last_line(bead.notes, "Escalated to") or "A question about the spec."
        add("spec-question", bead, why, f'forge decide {bead.id} "<answer>"')
    for bead in by_state("parked"):
        why = questions.parked_why(project, bead)
        if "not specified well enough" in why:
            # `forge decide` would start it without the spec check.
            command = f"forge spec {bead.id}  (fix what it lists, then: forge assign {bead.id})"
        elif "budget:" in why:
            command = f'raise [spend] per_bead_usd, then: forge decide {bead.id} "go on"'
        else:
            command = f'forge decide {bead.id} "<what to do>"'
        add("parked", bead, why, command)
    for bead in by_state("plan-review"):
        add("plan", bead, "The plan waits for your approval.", f"forge plan show {bead.id}")
    for bead in by_state("merge"):
        url = str(store.bead_state(bead.id).get("pr_url") or "")
        why = f"Passed review; the pull request waits for you: {url}" if url else "Passed review."
        add("merge", bead, why, f"forge show {bead.id}", pr_url=url)
    for bead in tracker.list(statuses=("closed",), labels=["loop:accept"]):
        waiting = findings.non_blocking_list(store.bead_dir(bead.id))
        why = (
            f"Merged. {len(waiting)} non-blocking finding(s) wait."
            if waiting
            else "Merged. No findings wait."
        )
        look = speccheck.look_items(bead.acceptance)
        if look:
            why += " Look at: " + "; ".join(look)
        add(
            "merged",
            bead,
            why,
            f"forge findings list {bead.id}; forge done {bead.id}",
            findings=len(waiting),
            look=look,
        )
    for bead in open_beads:
        if (
            not bead.assignee
            and state_of(bead) == NEW
            and (LABEL_FOLLOW_UP in bead.labels or LABEL_DISCOVERED in bead.labels)
        ):
            add(
                "follow-up",
                bead,
                "Suggested while other work was done: refine it and assign it, or drop it.",
                f"forge show {bead.id}",
            )
    for bead in by_state("blocked"):
        blockers = [d.id for d in bead.open_blockers]
        why = (
            f"Waiting for {', '.join(blockers)}."
            if blockers
            else _last_line(bead.notes, "Blocked:") or "Blocked."
        )
        add("blocked", bead, why, f"forge show {bead.id}", blockers=blockers)

    order = {kind: i for i, (kind, _) in enumerate(KINDS)}
    return sorted(items, key=lambda i: order[i.kind])  # stable: keeps the tracker's order


def render(items: list[Item]) -> str:
    if not items:
        return "Nothing is waiting for you."
    titles = dict(KINDS)
    lines: list[str] = []
    number = 0
    for kind, _ in KINDS:
        group = [i for i in items if i.kind == kind]
        if not group:
            continue
        lines.append(f"{titles[kind]}:")
        for item in group:
            number += 1
            lines.append(f"{number}. {item.bead}  {item.title}")
            lines.append(f"   {item.why}")
            lines.append(f"   -> {item.command}")
        lines.append("")
    return "\n".join(lines).rstrip()


def inbox(project: Project, *, send: bool = False) -> Result:
    items = collect(project)
    text = render(items)
    message = text
    sent = False
    if send:
        from forge.telegram.notify import Notifier

        notifier = Notifier(project.cfg)
        if not notifier.enabled:
            message += f"\n\nNot sent: Telegram is not set up ({notifier.problem()})."
        elif items and notifier.send(text, sound=False):
            sent = True
            message += "\n\nSent to Telegram."
        elif not items:
            message += "\n\nNothing to send."
        else:
            message += "\n\nNot sent: Telegram did not accept the message."
    return Result(
        True,
        message,
        data={"items": [asdict(i) for i in items], "count": len(items), "sent": sent},
    )


def cmd_inbox(args: Any) -> Result:
    from forge import cli

    if args.send:
        cli._human_only(args, "inbox --send")
    return inbox(cli._project(args), send=args.send)


def register(add: Any) -> None:
    p = add("inbox", cmd_inbox, "List everything that waits for you: merges, questions, plans.")
    p.add_argument("--send", action="store_true", help="human: also send it through Telegram")
