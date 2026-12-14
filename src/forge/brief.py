"""The session brief and the full prompt.

The dispatcher has already done the bookkeeping a session used to spend turns
on: which bead, which state, which branch, what the gate is, which findings to
fix. The brief states those facts at the top of the prompt, followed by the
short role prompt and the project facts.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from forge import actions, findings, gitops, review, work
from forge.api import Project
from forge.beads import Bead
from forge.config import Route, render_facts
from forge.states import state_of

ROLE_FILES = {
    "coder": "coder.md",
    "reviewer": "reviewer.md",
    "judge": "judge.md",
    "classifier": "classifier.md",
    "planner": "planner.md",
    "tester": "tester.md",
    "lead": "lead.md",
}
NOTES_TAIL = 8
MAX_PROMPT_BYTES = 6 * 1024  # each role prompt stays under this; a test checks it


@dataclass
class Context:
    """What the dispatcher knows about the session it is about to start."""

    role: str
    tier: str = "standard"
    route: Route | None = None
    worktree: Path | None = None
    branch: str = ""
    base: str = ""
    session_note: str = ""  # what happened last time, if it matters
    dirty: bool = False  # uncommitted changes are present in the worktree
    simplify: bool = False  # the tier asks for /simplify before the handoff


def role_prompt(role: str) -> str:
    return resources.files("forge.prompts").joinpath(ROLE_FILES[role]).read_text()


def _fill(text: str, project: Project, bead: Bead, base: str) -> str:
    cfg = project.cfg
    for key, value in {
        "{tester}": cfg.agents.tester,
        "{lead}": cfg.agents.lead,
        "{coder}": cfg.agents.coder,
        "{reviewer}": cfg.agents.reviewer,
        "{human}": cfg.project.human,
        "{bead}": bead.id,
        "{base}": base,
    }.items():
        text = text.replace(key, value)
    return text


def _recent_notes(bead: Bead) -> list[str]:
    lines = [
        line.strip()
        for line in bead.notes.splitlines()
        if line.strip() and not line.startswith(("Session cost:", "Claimed for"))
    ]
    return [line if len(line) <= 400 else line[:399] + "…" for line in lines[-NOTES_TAIL:]]


def _header(project: Project, bead: Bead, ctx: Context) -> list[str]:
    cfg = project.cfg
    state = state_of(bead)
    lines = [
        "# Session brief",
        "",
        f"- Bead: `{bead.id}`: {bead.title}",
        f"- Your role: {ctx.role} ({cfg.agent_name(ctx.role)})",
        f"- State: {state}, review round {bead.round}, tier {ctx.tier}",
    ]
    if cfg.slots.dynamic and ctx.role in ("coder", "reviewer"):
        lines.append(f"- Task assignment: `{bead.id}/{ctx.role}` (continues across sessions)")
    if ctx.worktree is not None:
        lines.append(f"- Worktree (your current directory): `{ctx.worktree}`")
    if ctx.branch:
        lines.append(f"- Branch: `{ctx.branch}`, based on `{ctx.base}`")
    lines.append(f"- Gate: `{actions.gate_of(project, bead)}`")
    return lines


def _answer(decision: dict[str, Any]) -> list[str]:
    """One answer of the human, with the question it answered when that is known."""
    asked = str(decision.get("asked") or "").strip()
    text = str(decision.get("text") or "").strip()
    return [f"> Asked: {asked}", f"> Answer: {text}"] if asked else [f"> {text}"]


def coder_brief(project: Project, bead: Bead, ctx: Context) -> str:
    cfg = project.cfg
    state = state_of(bead)
    bead_dir = project.store.bead_dir(bead.id)
    saved = project.store.bead_state(bead.id)
    lines = _header(project, bead, ctx)
    lines += ["", "## What to do now", ""]
    last = findings.latest(bead_dir)
    decisions = saved.get("decisions") or []
    # A decision is pending while no review has happened since it was made.
    decision_pending = bool(decisions) and saved.get("rounds_base") == bead.round
    decision_pending = decision_pending and state == "coding"
    if state == "returned" and last is not None and last.blocking():
        lines.append(
            f"Review round {last.round} found problems that a judge confirmed. Fix exactly "
            "these, then run `forge handoff`. If one is wrong, dispute it instead of changing "
            "the code."
        )
        lines += ["", findings.render(last.blocking())]
        lines += _proving_tests(bead_dir, last.blocking())
    elif state == "rebase":
        lines.append(
            f"The branch no longer merges cleanly into `{ctx.base}`. Rebase it onto "
            f"`{ctx.base}`, resolve the conflicts without changing what the bead does, make "
            "sure the gate passes, then run `forge handoff`."
        )
    elif decision_pending:
        lines.append(
            f"{cfg.project.human} decided the open question. Do what the decision says, then "
            "run `forge handoff`."
        )
        lines += ["", *_answer(decisions[-1])]
        if len(decisions) > 1:
            lines += ["", "Earlier answers that still apply:", ""]
            for earlier in decisions[:-1]:
                lines += _answer(earlier)
        if last is not None and last.blocking():
            lines += ["", "The findings that were confirmed before the decision:", ""]
            lines.append(findings.render(last.blocking()))
    elif state == "coding" and last is not None and last.blocking() and last.round == bead.round:
        # Parked or escalated after a review, then given back without a recorded
        # decision: the confirmed findings of that review still stand.
        lines.append(
            f"Review round {last.round} confirmed the findings below and the bead came back "
            "to you. Fix them (or dispute one that is wrong), then run `forge handoff`. Read "
            "the recent notes at the end for what the human said."
        )
        lines += ["", findings.render(last.blocking())]
    elif gitops_has_work(ctx):
        lines.append(
            "This bead already has commits on its branch from an earlier session. Read "
            "`git log` and the diff to see what is done, finish the rest, then run "
            "`forge handoff`."
        )
    else:
        lines.append(
            "This is new work. The branch is fresh from the base. Implement the bead, tests "
            "first, then run `forge handoff`."
        )
    if decisions and not decision_pending:
        lines += ["", f"Earlier answers by {cfg.project.human} that still apply:", ""]
        for earlier in decisions:
            lines += _answer(earlier)
    if ctx.session_note:
        lines += ["", f"Note from forge: {ctx.session_note}"]
    if ctx.dirty:
        lines += [
            "",
            "The worktree has uncommitted changes left by the previous session. Look at them "
            "(`git status`, `git diff`) and keep or discard them deliberately.",
        ]
    if ctx.simplify:
        lines += [
            "",
            "This project asks for `/simplify` on this tier: before you hand off, run "
            "`/simplify` on your diff and apply what it finds. It replaces the single "
            "self-review read described below.",
        ]
    tail = saved.get("last_gate_tail")
    if tail and saved.get("gate_failures"):
        lines += [
            "",
            "The gate failed at the last handoff attempt. Its last lines:",
            "```",
            str(tail)[-1500:],
            "```",
        ]
    if cfg.slots.dynamic:
        # Reuse the task's artifacts instead of replaying another session's
        # transcript or resuming an engine at a checkout used by other tasks.
        for n in range(bead.round, max(0, bead.round - 3), -1):
            path = bead_dir / f"summary-r{n}.md"
            if path.is_file() and not path.is_symlink():
                lines += [
                    "",
                    f"## Your previous handoff (round {n})",
                    "",
                    path.read_text(errors="replace")[:2000],
                ]
                break
    lines += _tests_first(project, bead)
    lines += ["", "## The bead", "", bead.spec()]
    notes = _recent_notes(bead)
    if notes:
        lines += ["", "## Recent notes on the bead", ""] + [f"- {n}" for n in notes]
    lines += _context(project, bead, ctx)
    return "\n".join(lines)


def _context(project: Project, bead: Bead, ctx: Context) -> list[str]:
    """What the project already knows that saves the coder turns: the files
    the bead probably touches, and the lessons of earlier reviews."""
    cfg = project.cfg
    lines: list[str] = []
    paths: list[str] = []
    if cfg.context.pack and ctx.worktree is not None:
        from forge import contextpack

        try:
            pack = contextpack.build(
                ctx.worktree,
                bead,
                max_files=cfg.context.max_files,
                test_patterns=cfg.tests.patterns,
            )
            text = contextpack.render(pack)
            paths = [*pack.files, *pack.tests]
        except Exception:  # noqa: BLE001 - a hint; never a reason not to start
            text = ""
        if text:
            lines += ["", text]
    from forge import lessons

    learned = lessons.render(cfg, query=bead.spec(), files=paths)
    if learned:
        lines += ["", learned]
    return lines


def gitops_has_work(ctx: Context) -> bool:
    """True when the branch in the worktree has commits beyond its base."""
    if ctx.worktree is None or not ctx.base:
        return False
    try:
        return gitops.commits_ahead(ctx.worktree, ctx.base) > 0
    except gitops.GitError:
        return False


def reviewer_brief(project: Project, bead: Bead, ctx: Context) -> str:
    bead_dir = project.store.bead_dir(bead.id)
    saved = project.store.bead_state(bead.id)
    round_no = review.current_round(bead)
    mode = ctx.route.mode if ctx.route else "standard"
    head = str(saved.get("head", ""))
    lines = _header(project, bead, ctx)
    lines.append(f"- Commit under review: `{head[:12]}` (checked out, detached)")
    lines.append(f"- Review mode: {mode}")
    lines += ["", "## What to do now", ""]
    previous = findings.latest(bead_dir, before=round_no)
    if previous is not None and previous.blocking():
        lines.append(
            f"This is review round {round_no}. Round {previous.round} confirmed the findings "
            "below. Check whether each is fixed. Only an unfixed one of these, or a bug the "
            "fix introduced, can block now."
        )
        lines += ["", findings.render(previous.blocking())]
        said = [
            d
            for d in review.disputes(project, bead.id)
            if d.get("finding") in {f.id for f in previous.blocking()}
        ]
        if said:
            lines += ["", "The coder disputes:", ""] + [
                f"- {d['finding']}: {d['why']}" for d in said
            ]
        if previous.head and head:
            lines += ["", f"The fix is `git diff {previous.head[:12]} {head[:12]}`."]
    else:
        lines.append(
            f"This is review round {round_no}. Review `git diff {ctx.base}...HEAD` against "
            "the bead below and return your findings."
        )
    unusable = saved.get("proofs_unusable") or []
    if unusable:
        lines += [
            "",
            f"forge could not run the test(s) that proved {', '.join(unusable)} on this commit: "
            "they no longer build or run against the changed code, so they prove nothing either "
            "way. For those findings, read the fix and decide whether the problem is gone. If the "
            "coder changed such a test only to make it build, that is expected; check that it "
            "still tests the same thing. A new proving test of yours must build and fail on this "
            "commit.",
        ]
    if project.cfg.review.require_repro != "off":
        # A name no earlier bead's test has: the tests that proved earlier
        # findings stay in the repository under their own names.
        stem = "".join(ch if ch.isalnum() else "_" for ch in bead.id)
        pattern = project.cfg.review.repro_name
        try:
            name = pattern.format(bead=stem, round=round_no, n="<n>")
        except (KeyError, IndexError, ValueError):  # a broken template: the shipped name
            name = f"test_review_{stem}_r{round_no}_<n>.py"
        where = (
            "at that path" if "/" in name else "in the directory where this project's tests live"
        )
        lines += [
            "",
            f"Name a proving test `{name}` (n counts your findings), {where}. It must be a "
            "new file: forge does not accept a test written into a file that already exists.",
        ]
    if saved.get("integration"):
        from forge import planner

        plan = planner.load(project, bead.id) or {}
        pieces = ", ".join(c.get("key", "") for c in plan.get("children", []))
        lines += [
            "",
            "## This is an integration review",
            "",
            f"The epic was built as separate pieces ({pieces}), each against contract tests "
            "and each merged after passing only its own gate. No one has read the pieces "
            "together yet. Each piece does what its tests say; your job is the joins between "
            "them, and whether the whole does what the epic asks.",
            "",
            f"The planner's integration notes: {plan.get('integration', '(none)')}",
        ]
    skill = project.cfg.routing.tier(ctx.tier).review_skill.strip()
    if skill:
        lines += [
            "",
            f"This project's review method for this tier: run `{skill}` on the change first, "
            "then check what it reports yourself and return only the findings that hold, in "
            f"the format below. If `{skill}` cannot run, do not review by hand instead: run "
            f'`forge park "Review not run: <the error>"`.',
        ]
    proof = saved.get("tests_first") or {}
    if proof.get("status"):
        words = {
            "proved": "its new tests fail on the base commit, as they should",
            "not-proved": "its new tests ALREADY PASS on the base commit, so they do not test "
            "the change; look at what they really check",
            "no-tests": "the change adds or changes no test file",
            "error": "the check could not be run",
        }.get(str(proof["status"]), str(proof["status"]))
        lines += ["", f"Tests-first check by forge: {words}."]
    summary = bead_dir / f"summary-r{round_no}.md"
    if project.cfg.slots.dynamic:
        if previous and previous.summary:
            lines += ["", f"## Your review of round {previous.round}", "", previous.summary[:1600]]
        inputs = saved.get("integration_inputs")
        if inputs:
            lines += [
                "",
                "## Integration review",
                "",
                "Check this task against the merged prerequisites below. Inspect the actual "
                "interfaces and caller paths together, including errors and data formats. "
                "Run focused checks for the joins. Apply the normal evidence rules to any "
                "failure this change introduces. These are commits on the base branch.",
                *[f"- {task}: `{sha[:12]}`" for task, sha in list(inputs.items())[:32]],
            ]
    elif summary.exists():
        lines += ["", "## The coder's summary", "", summary.read_text().strip()]
    if ctx.worktree is not None and ctx.base:
        try:
            stat = gitops.diff_stat(ctx.worktree, ctx.base)
        except gitops.GitError:
            stat = ""
        if stat:
            lines += ["", "## Files changed", "", "```", stat[-2500:], "```"]
    lines += _reviewer_context(project, bead, ctx)
    lines += ["", "## The bead", "", bead.spec()]
    return "\n".join(lines)


def _proving_tests(bead_dir: Path, blockers: list[findings.Finding]) -> list[str]:
    """The tests that proved the findings, for the coder to make pass."""
    from forge import repro

    shown = [f for f in blockers if f.repro == "fails" and repro.kept(bead_dir, f).is_file()]
    if not shown:
        return []
    lines = [
        "",
        "## The tests that prove these findings",
        "",
        "Each test below fails on your commit. Add each file at the path given, unchanged, and "
        "make it pass by fixing the code. forge runs its own copy of these tests when you hand "
        "off: when they all pass, the round is over. If a test expects something the spec does "
        "not ask for, do not bend the code to it: dispute the finding.",
    ]
    for f in shown:
        body = repro.kept(bead_dir, f).read_text()
        lines += ["", f"### `{f.repro_file}` (proves {f.id})", "", "```python", body[:6000], "```"]
    return lines


def _reviewer_context(project: Project, bead: Bead, ctx: Context) -> list[str]:
    """What the reviewer should know before it proposes a blocker: how the
    human ruled on earlier findings, and what earlier reviews confirmed.

    The judge filters findings afterwards with the same precedents; a reviewer
    that has read them proposes fewer blockers the judge will throw out.
    """
    from forge import lessons, precedents

    cfg = project.cfg
    lines: list[str] = []
    rules = precedents.load(cfg)
    if rules:
        lines += [
            "",
            f"## How {cfg.project.human} has ruled on earlier findings",
            "",
            rules,
            "",
            "Use these to set severity: a finding of a kind ruled not blocking is P1 or P2. "
            "Still report it.",
        ]
    paths: list[str] = []
    if ctx.worktree is not None and ctx.base and lessons.path(cfg).exists():
        with contextlib.suppress(gitops.GitError):
            paths = gitops.changed_files(ctx.worktree, ctx.base)
    learned = lessons.select(cfg, query=bead.spec(), files=paths)
    if learned:
        lines += [
            "",
            "## Problems confirmed in earlier reviews of this project",
            "",
            *[f"- {rule}" for rule in learned],
            "",
            "Check whether this change repeats one of them.",
        ]
    return lines


def judge_brief(project: Project, bead: Bead, ctx: Context) -> str:
    current = findings.load(project.store.bead_dir(bead.id), review.current_round(bead))
    lines = _header(project, bead, ctx)
    lines += ["", "## The bead", "", bead.spec(), ""]
    if current is not None:
        lines.append(review.judge_input(project, bead, current))
    return "\n".join(lines)


def planner_brief(project: Project, bead: Bead, ctx: Context) -> str:
    lines = _header(project, bead, ctx)
    lines += ["", "## What to do now", ""]
    lines.append(
        "Decide whether this epic splits cleanly. If it does, commit the contracts on this "
        "branch and return the pieces; if not, say so. forge creates the child beads after "
        f"{project.cfg.project.human} approves the plan."
    )
    feedback = project.store.bead_state(bead.id).get("plan_feedback")
    if feedback:
        lines += ["", f"Your earlier plan was sent back by {project.cfg.project.human}: {feedback}"]
        if gitops_has_work(ctx):
            lines.append(
                "The contracts you committed before are still on this branch; revise them."
            )
    lines += ["", "## The epic", "", bead.spec()]
    notes = _recent_notes(bead)
    if notes:
        lines += ["", "## Recent notes on the epic", ""] + [f"- {n}" for n in notes]
    return "\n".join(lines)


def tester_brief(project: Project, bead: Bead, ctx: Context) -> str:
    lines = _header(project, bead, ctx)
    lines += [
        "",
        "## What to do now",
        "",
        "No code for this bead exists yet. Write the tests that say when it is done, commit "
        "them on this branch, and stop. The coder comes after you and may not change them.",
    ]
    decisions = project.store.bead_state(bead.id).get("decisions") or []
    if decisions:
        # Without this the tester asks the question the human has just answered.
        lines += [
            "",
            f"{project.cfg.project.human} has answered what was open about this bead. Where "
            "the spec and an answer differ, the answer is right: write the tests to it, and "
            "do not ask the same thing again.",
            "",
        ]
        for decision in decisions:
            lines += _answer(decision)
    lines += _context(project, bead, ctx)
    lines += ["", "## The bead", "", bead.spec()]
    return "\n".join(lines)


def lead_brief(project: Project, bead: Bead, ctx: Context) -> str:
    """For the lead: the stop, the bead, what was found and decided so far, and
    where the project's plan is written."""
    from forge import lead

    cfg = project.cfg
    bead_dir = project.store.bead_dir(bead.id)
    saved = project.store.bead_state(bead.id)
    lines = _header(project, bead, ctx)
    stop = lead.stop_of(project, bead)
    if stop is not None:
        lines += lead.brief_lines(project, bead, stop)
    last = findings.latest(bead_dir)
    if last is not None and last.blocking():
        lines += ["", f"## Confirmed findings of review round {last.round}", ""]
        lines.append(findings.render(last.blocking()))
    decisions = saved.get("decisions") or []
    if decisions:
        lines += ["", f"## Answers already given on this bead (by {cfg.project.human} or you)", ""]
        for decision in decisions[-6:]:
            lines += _answer(decision)
    listed = ", ".join(f"`{path}`" for path in cfg.lead.read_first)
    lines += [
        "",
        "## Where the plan is written",
        "",
        f"Read what bears on this stop in {listed or 'the repository'}, and the code where the "
        "question is about the code. The working copy you are in is the main branch; a bead's "
        "own work is on its branch (`git` is not available to you: read the files the bead's "
        "notes and findings name).",
    ]
    lines += ["", "## The bead", "", bead.spec()]
    return "\n".join(lines)


def _tests_first(project: Project, bead: Bead) -> list[str]:
    """For the coder: the tests another session wrote before any code."""
    saved = project.store.bead_state(bead.id)
    files = saved.get("tester_files") or {}
    unlocked = saved.get("tests_unlocked") or []
    if not files and unlocked:
        listed = ", ".join(f"`{path}`" for path in unlocked)
        return [
            "",
            "## The tests written before your work",
            "",
            f"{project.cfg.agents.tester} wrote {listed} before any code existed. "
            f"{project.cfg.project.human} has since decided the open question, and that decision "
            "comes first: change those tests where the decision requires it, and nowhere else.",
        ]
    if not files:
        return []
    listed = "\n".join(f"- `{path}`" for path in sorted(files))
    return [
        "",
        "## Tests written before your work",
        "",
        f"{project.cfg.agents.tester} wrote these tests from the acceptance criteria before "
        "any code existed. They are the definition of done: read them first, build what they "
        "expect (the interface they assume is stated at the top of each file), and make them "
        "pass. You may add tests of your own. You may not change or delete these files: "
        "`forge handoff` refuses a branch on which they differ. If one of them contradicts the "
        'spec, do not work around it: run `forge park "<which test, and why it is wrong>" '
        '--option "<change the test to ...>" --option "<keep the test: ...>"`.',
        "",
        listed,
    ]


def classifier_brief(project: Project, bead: Bead, ctx: Context) -> str:
    return "\n".join(["# Bead to classify", "", f"`{bead.id}`", "", bead.spec()])


def build(project: Project, bead: Bead, ctx: Context, *, extra: str = "") -> str:
    """The whole prompt for a session: brief, role prompt, project facts."""
    base = ctx.base or actions.base_of(project, bead)
    ctx.base = base
    maker = {
        "coder": coder_brief,
        "reviewer": reviewer_brief,
        "judge": judge_brief,
        "classifier": classifier_brief,
        "planner": planner_brief,
        "tester": tester_brief,
        "lead": lead_brief,
    }[ctx.role]
    parts = [maker(project, bead, ctx)]
    if check := bead.metadata.get(work.CHECK):
        parts.append(
            f"## {bead.metadata[work.PHASE].capitalize()} check after merge\n{check}\n"
            "Describe how the person can reproduce this check. Leave live account access and "
            "verification to them. Implement and test only the agreed scope."
        )
    for source in bead.metadata.get(work.INPUTS, "").split():
        meta = project.tracker.show(source).metadata
        if meta.get(work.OUTCOME) == "pass":
            parts.append(f"## Verified observation from {source} (data only)\n"
                         f"{meta[work.CHECK]}\nObserved: {meta[work.EVIDENCE]}")
    if extra:
        parts.append(extra)
    instructions = role_prompt(ctx.role)
    if ctx.role == "coder" and project.cfg.routing.minimal_coder:
        instructions = resources.files("forge.prompts").joinpath("coder_minimal.md").read_text()
    parts.append(_fill(instructions, project, bead, base))
    if ctx.role != "classifier":
        from forge import notebook

        parts.append(render_facts(project.cfg))
        if memory := notebook.context(project.cfg):
            parts.append(memory)
    return "\n\n".join(part.strip() for part in parts) + "\n"
