# Roadmap

Ideas that came up while building forge and were not part of the brief. None is decided. They are in rough order of how much they would help.

## Found while building

- **One message, not two, when forge parks a bead.** forge sends its own line ("tst-12 parked: review not run") and the state change then produces the decision message for the same bead. The second should carry the first's text and the first should go.
- **Capture real limit replies and tool output as fixtures.** The Claude rate-limit fixture is real (from the evidence). The Codex and agy limit replies, `mutmut results`, and `gh` output are written from documentation. The first time each is seen for real (the smoke test, a real limit), save it under `tests/fixtures/` and point the parser tests at it.
- **Trim the sandbox settings.** The first real runs (2026-11-29) showed the generated Claude Code settings work: a session codes, commits and hands off inside them, and a write outside, a read of `~/.ssh` and a network call are refused. What was never needed has not been looked at yet.
- **A hold before the merge for what the judge waves through.** The judge agreed with the human on 66% of past rulings at best (QUESTIONS.md, question 11). An optional state between the judge's ruling and the merge, where the human sees the findings ruled not blocking and can overrule one, would keep a wrong ruling out of `main`.
- **A real review return has not been seen.** Every real bead so far passed review in round 1, so the judge has only run in the evaluation, not inside the loop on a real diff.
- **A `flash` shortcut for agy** in `forge route set`, once the model id is known (see QUESTIONS.md, question 9).
- **Prices for Codex and Gemini.** Their sessions report tokens but no cost, so they count as $0 in the budgets (QUESTIONS.md, question 8). Per-token prices in `prices.json` would turn them into estimates.
- **Ask Herdr, not its saved file, for pane names.** `forge layout` reads pane names from Herdr's `docs.json` because `herdr-app ls` does not show them. If Herdr adds the name to `ls`, use that.
- **Reviewer slots.** There is one reviewer worktree, so reviews and rulings run one at a time. With three or four coder slots the reviewer becomes the queue. A small pool of review worktrees would remove that.
- **A cheaper judge for clear cases.** The judge runs on Opus for every round that has a proposed blocker. A first pass on Sonnet that may only answer "clearly blocks", "clearly does not" or "unsure" would save most of that; `forge eval judge` can measure whether it is safe.
- **Per-finding feedback into the reviewer.** `forge stats` knows how often a reviewer's proposed blockers are overruled. A reviewer route with a high overrule rate could be flagged, or its prompt given the precedents as well.
- **Auto-rebase without a session.** A rebase that applies cleanly could be done by forge itself. It was left out because a conflict-free rebase is exactly the case where the merge would not have failed; it would matter for pull requests that GitHub reports as behind.
- **`forge migrate --all-tiers`.** Migration maps the old coder and reviewer to the standard tier only. A project that ran entirely on Codex and agy may want every tier mapped away from Claude in one step.

## The team, after the 20-pair test (proposed, not built)

- **A tester role before the coder.** A model of one family turns each acceptance criterion into a failing test; a model of another family makes them pass. "Done" is then a test, not a reading.
- **A verifier for findings that come without a test.** Today such a P0 is listed. A short session on another family proved 19 of 20 true claims and refuted 20 of 20 false ones at about $0.09 each; it could try before the finding is listed.
- **Review depth by risk.** A trivial change whose tests were written first and pass could merge with no reviewer session, which is about half the cost of a bead.
- **A usage scheduler.** Give each job to the provider with the most headroom against its reset time, never the coder's family for the check. The test found no reason to keep the judge on Opus or on Claude.
- **Blind questions.** When forge asks the human, record the answer before showing any recommendation; the old rulings were anchored by one. (For questions about what to build, the user chose to see the agent's pick: D77. This stays open for rulings on findings.)

## For the app

- **A read model.** `events.jsonl` is append-only and complete, but an app would rather ask "what is the state of every bead now, with its cost and its open findings" in one call. `forge status --json`, `forge inbox --json` and `forge show --json` are that today; a single `forge snapshot --json` would save round trips.
- **Rotate `events.jsonl`.** Tool calls make it grow by a line each. Nothing reads further back than `forge stats --since`, so it can be rotated by month.
- **An approval log.** Every `forge decide`, `plan approve` and `done` is in the event stream; a view of "what I approved and when" is one filter away.
- **Reach.** The app listens on this computer only. A phone needs either Tailscale to this machine or a signed-in page. Start at login is `forge service install`, which is the user's to run. There is no packaged app or installer.
- **Other languages.** The command that runs a proving test and the template of a new project are Python and pytest only.
- **In the page.** Settings (routing, budgets), the diff of a bead, a history of what the person decided, approving a plan with a button (today: in the chat).
- **A cheaper tester and a lighter review.** After D85 these two are most of a bead's cost. Candidates, each to be measured the way the cheap coder was: the tester on Haiku, no reviewer session for a bead whose tests came first and pass (review depth by risk), a reviewer on Haiku for small diffs.
- **The helper chat costs about $0.11 a turn** on Sonnet with a resumed session. A cheaper model, or a fresh short session per turn with the conversation passed in, should be tried.
- **The dispatcher is one 2,000-line class.** Splitting it into a package (preparing a job, what follows each kind of job, budgets, pull requests) is a pure move that has not been done.
- **The page check in the gate.** `scripts/ui-check.sh` clicks every button of the page in headless Chrome against a made-up project. It is run by hand, because it needs Chrome; a project's CI could run it.
- **The research tools stay where they are.** `evaljudge.py`, `bench.py` and `benchbuild.py` (1,700 lines) were to move to their own package. Two runtime modules use `evaljudge` (`watch` for its fallback settings, `rulings` to import the old cases), and loading all three costs little at start, so the move would only tidy. Not done.
- **Rotating `events.jsonl`.** The app now reads only the lines added since it last looked, which removes the cost that rotation was meant to remove. Rotating would also cut the history that `forge show` and the "passed their first review" figure read, so it is not done.
- **One description of events for the terminal too.** The page and a bead's history share `describe.py`. `forge watch` keeps its own terse form (`watch.describe_event`), which is written for a narrow pane.

## From the first real project (the backpack firmware, 2026-11-30)

- **Done (D90 to D92): a first answerer for questions about the spec.** Built as the lead. Still open: a measurement of how often its answers are the ones the person would have given, and what a lead session really costs.
- **A spending cap per project.** `[spend] per_day_usd` counts every forge project on the machine, so the first project of the day used up the second one's allowance.
- **Done (D94): say when a run is finished.**
- **Done (D93): wait out an outage.** Three sessions that could not reach the API parked a bead; forge now waits and tries again.
- **Beads that no test can prove go round more often.** The ESP-IDF glue beads (no host test possible) took up to three review rounds, each with a new finding; the tested beads mostly passed in one or two. A reviewer of such a bead might be limited to one round of blocking findings, the rest listed.
- **The assumed costs do not know the hard tier on a real project.** The two largest beads cost $4 to $5 each (an Opus session of 114 turns), against an assumed $0.35 for a hard coder session.
- **Restarting the person's own app.** The assistant could not restart a `forge app` the person had started (the permission system refused), so a fix to the app waited for the person. The app could restart itself when its code changes and nothing is being typed.
- **Done (2026-12-01): the "tests failed first" proof runs inside a session's sandbox.** On the backpack project 59 of 64 checks ended as "error"; all 39 saved errors read `could not create directory of '.git/worktrees/tests-first-…': Operation not permitted`. The base checkout is now a copy that shares the project's objects (`git clone --shared`), which writes nothing into `.git`, and the error text shows git's `fatal:` line. Not built: a second attempt by `forge run` outside the session. It is only worth building if a real run still shows "error".
- **A budget raise restarts the count of review rounds.** Found in the backpack records (2026-12-01): when the lead allowed a bead more money, `rounds_base` was set to the current round, so a bead got 4 review rounds with a limit of 3. Every blocking finding in those rounds was proven by a test, so nothing went wrong, but the limit is looser than it reads.
- **From the first run with the lead (2026-12-01):** (1) the closing notice should say "finished" when everything assigned is merged and only suggestions wait; (2) budget warnings should not ring while the lead is on; (3) a criterion that can only be checked by looking ("no text overlaps") is not checked by the reviewer: the spec check or `forge lead check` should ask for a measurable form, and a screen bead should carry a test of its pictures; (4) a lead decision that changes how something looks could be marked for the person to look at afterwards, without stopping the work.

