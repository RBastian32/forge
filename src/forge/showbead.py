"""``forge show <bead>``: one bead's history as a timeline.

Merges the event stream, the session records, the stored review findings and
the commits on the bead's branch into one chronological list. Everything is
also in ``Result.data`` for a UI. Money figures are estimates ("est.").
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Any

from forge import describe, gitops
from forge.api import Project, Result
from forge.beads import META_BRANCH, TrackerError
from forge.states import state_of

EVENT_KINDS = ("state_changed", "decision", "promotion", "gate", "merge", "rate_limit", "notice")


def _epoch(value: Any) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return 0.0


def _money(value: Any) -> str:
    return f"${float(value):.2f} est." if isinstance(value, (int, float)) else "cost unknown"


def _seconds(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return ""
    total = int(value)
    return f"{total // 60}m{total % 60:02d}s" if total >= 60 else f"{total}s"


def _event_text(e: dict[str, Any]) -> str:
    kind = e.get("type")
    if kind == "state_changed":
        text = (
            f"{e.get('source', '?')} -> {e.get('target', '?')} ({e.get('action')} by {e.get('by')})"
        )
        if e.get("round"):
            text += f", round {e['round']}"
        return text + (f": {e['reason']}" if e.get("reason") else "")
    if kind == "decision":
        return f"decision ({e.get('outcome')}): {e.get('text', '')}".rstrip(": ")
    if kind == "promotion":
        return f"promoted from tier {e.get('source')} to {e.get('target')}: {e.get('reason', '')}"
    if kind == "gate":
        verdict = "passed" if e.get("passed") else "failed"
        return f"gate at {e.get('where')} {verdict} ({e.get('seconds', '?')}s)"
    if kind == "merge":
        where = e.get("url") or (str(e.get("sha", ""))[:9])
        return f"merged into {e.get('base', '?')} {where}".strip()
    if kind == "rate_limit":
        return f"{e.get('provider')} hit its usage limit: {e.get('message', '')}".rstrip(": ")
    return str(e.get("text", ""))


def _session_entry(s: dict[str, Any]) -> dict[str, Any]:
    bits = [
        f"{s.get('role')} session ({s.get('label') or s.get('engine') or '?'}): {s.get('outcome')}",
        _money(s.get("cost_usd")),
    ]
    if s.get("turns") is not None:
        bits.append(f"{s['turns']} turns")
    if s.get("wall_seconds") is not None:
        bits.append(_seconds(s["wall_seconds"]) + " wall")
    return {
        "at": s.get("ended") or s.get("started") or "",
        "kind": "session",
        "text": ", ".join(bits),
        "session": s.get("session", ""),
        "log": s.get("log", ""),
    }


def _finding_entries(review: Any) -> list[dict[str, Any]]:
    out = []
    for f in review.findings:
        text = f"round {review.round} {f.id} [{f.severity}] {f.where()}: {f.title}"
        if f.proposed:
            text += " (proposed as blocking)"
        if f.ruling:
            text += f"; ruling: {f.ruling}" + (f" ({f.ruling_reason})" if f.ruling_reason else "")
        elif f.demoted:
            text += f"; not blocking: {f.demoted}"
        out.append(
            {
                "at": review.submitted_at,
                "kind": "finding",
                "text": text,
                "round": review.round,
                "finding": f.id,
                "severity": f.severity,
                "proposed": f.proposed,
                "ruling": f.ruling,
                "ruling_reason": f.ruling_reason,
            }
        )
    return out


def _commits(
    project: Project, branch: str, base: str, merged: dict[str, Any] | None
) -> list[dict[str, Any]]:
    primary = project.cfg.primary
    rows: list[str] = []
    if branch and gitops.branch_exists(primary, branch):
        proc = gitops.git(
            primary,
            "log",
            "--reverse",
            "--format=%H%x09%cI%x09%s",
            f"{base}..{branch}",
            check=False,
        )
        if proc.returncode == 0:
            rows = [r for r in proc.stdout.splitlines() if r.strip()]
    commits = []
    for row in rows:
        sha, _, rest = row.partition("\t")
        when, _, subject = rest.partition("\t")
        commits.append({"sha": sha, "at": when, "subject": subject})
    if not commits and merged and merged.get("sha"):
        sha = str(merged["sha"])
        proc = gitops.git(primary, "log", "-1", "--format=%cI%x09%s", sha, check=False)
        when, _, subject = proc.stdout.strip().partition("\t")
        commits.append({"sha": sha, "at": when or merged.get("ts", ""), "subject": subject})
    return commits


def timeline(project: Project, bead_id: str) -> Result:
    from forge import actions, findings

    try:
        bead = project.tracker.show(bead_id)
    except TrackerError:
        return Result.fail(f"No bead {bead_id}.", 2)
    store = project.store
    events = [e for e in store.events_so_far() if e.get("bead") == bead.id]
    sessions = [s for s in store.sessions_so_far() if s.get("bead") == bead.id]
    reviews = findings.load_all(store.bead_dir(bead.id))
    base = actions.base_of(project, bead)
    branch = (
        bead.metadata.get(META_BRANCH, "") or gitops.find_branch(project.cfg.primary, bead.id) or ""
    )
    merge_event = next((e for e in reversed(events) if e.get("type") == "merge"), None)
    commits = _commits(project, branch, base, merge_event)

    by_id = {str(s.get("session")): s for s in sessions}
    placed: set[str] = set()
    entries: list[dict[str, Any]] = []
    for e in events:
        kind = e.get("type")
        if kind in EVENT_KINDS:
            entries.append(
                {
                    "at": e.get("ts", ""),
                    "kind": kind,
                    "text": _event_text(e),
                    "plain": describe.plain(e, project.cfg),
                }
            )
        elif kind == "session_ended":
            record = by_id.get(str(e.get("session")), e)
            entries.append(_session_entry(record))
            placed.add(str(e.get("session")))
    for s in sessions:  # a record whose event is missing goes in by its time
        if str(s.get("session")) not in placed:
            entry = _session_entry(s)
            at = _epoch(entry["at"])
            index = next((i for i, x in enumerate(entries) if _epoch(x["at"]) > at), len(entries))
            entries.insert(index, entry)
    for review in reviews:
        found = _finding_entries(review)
        if not found:
            continue
        # The findings were submitted during the reviewer session of that round.
        sid = [
            str(s.get("session"))
            for s in sessions
            if s.get("role") == "reviewer" and s.get("round") == review.round
        ]
        where: int | None = next(
            (
                i
                for i in range(len(entries) - 1, -1, -1)
                if entries[i]["kind"] == "session" and entries[i].get("session") in sid
            ),
            None,
        )
        if where is None:
            at = _epoch(review.submitted_at)
            where = next((i for i, x in enumerate(entries) if _epoch(x["at"]) > at), len(entries))
        entries[where:where] = found
    for c in commits:
        text = f"commit {c['sha'][:9]} {c['subject']}"
        entry = {"at": c["at"], "kind": "commit", "text": text, "sha": c["sha"]}
        at = _epoch(entry["at"])
        # a commit is placed by its time, after everything that happened up to it
        index = next((i for i, x in enumerate(entries) if _epoch(x["at"]) > at), len(entries))
        entries.insert(index, entry)

    known = [s["cost_usd"] for s in sessions if isinstance(s.get("cost_usd"), (int, float))]
    total = round(sum(known), 4)
    header = {
        "bead": bead.id,
        "title": bead.title,
        "state": state_of(bead),
        "tier": actions.tier_of(bead),
        "round": bead.round,
        "assignee": bead.assignee,
        "status": bead.status,
        "branch": branch,
        "base": base,
        "cost_usd": total,
        "sessions": len(sessions),
        "unknown_cost_sessions": len(sessions) - len(known),
    }
    lines = [
        f"{bead.id}: {bead.title}",
        f"State {header['state']}, tier {header['tier']}, round {bead.round}, "
        f"assignee {bead.assignee or '-'}, status {bead.status}",
        f"Branch {branch or '-'}, base {base}",
        f"Cost ${total:.2f} est. over {len(sessions)} session(s)"
        + (
            f" ({header['unknown_cost_sessions']} with unknown cost)"
            if len(sessions) > len(known)
            else ""
        ),
        "",
    ]
    if entries:
        for entry in entries:
            stamp = str(entry["at"]).replace("T", " ")[:19]
            lines.append(f"{stamp}  {entry['kind']:<13} {entry['text']}")
    else:
        lines.append("forge has not touched this bead yet.")
    return Result(
        True,
        "\n".join(lines),
        data={
            **header,
            "timeline": entries,
            "events": events,
            "sessions_data": sessions,
            "reviews": [asdict(r) for r in reviews],
            "commits": commits,
        },
    )


def cmd_show(args: Any) -> Result:
    from forge import cli

    return timeline(cli._project(args), args.bead)


def register(add: Any) -> None:
    p = add("show", cmd_show, "Show one bead's timeline: sessions, findings, rulings, commits.")
    p.add_argument("bead")
