# Roadmap

Ideas that came up while building forge and were not part of the brief. None is decided. They are in rough order of how much they would help.

## Found while building

- **One message, not two, when forge parks a bead.** forge sends its own line ("tst-12 parked: review not run") and the state change then produces the decision message for the same bead. The second should carry the first's text and the first should go.
- **Capture real limit replies and tool output as fixtures.** The Claude rate-limit fixture is real (from the evidence). The Codex and agy limit replies, `mutmut results`, and `gh` output are written from documentation. The first time each is seen for real (the smoke test, a real limit), save it under `tests/fixtures/` and point the parser tests at it.
- **Check the sandbox settings against a real session and trim them.** The generated Claude Code settings (writable directories, allowed domains, deny rules) are a first guess that only a real session can confirm. After the smoke test, record what was refused and what was never needed.
- **A `flash` shortcut for agy** in `forge route set`, once the model id is known (see QUESTIONS.md, question 9).
- **Prices for Codex and Gemini.** Their sessions report tokens but no cost, so they count as $0 in the budgets (QUESTIONS.md, question 8). Per-token prices in `prices.json` would turn them into estimates.
- **Ask Herdr, not its saved file, for pane names.** `forge layout` reads pane names from Herdr's `docs.json` because `herdr-app ls` does not show them. If Herdr adds the name to `ls`, use that.
- **Reviewer slots.** There is one reviewer worktree, so reviews and rulings run one at a time. With three or four coder slots the reviewer becomes the queue. A small pool of review worktrees would remove that.
- **A cheaper judge for clear cases.** The judge runs on Opus for every round that has a proposed blocker. A first pass on Sonnet that may only answer "clearly blocks", "clearly does not" or "unsure" would save most of that; `forge eval judge` can measure whether it is safe.
- **Per-finding feedback into the reviewer.** `forge stats` knows how often a reviewer's proposed blockers are overruled. A reviewer route with a high overrule rate could be flagged, or its prompt given the precedents as well.
- **Auto-rebase without a session.** A rebase that applies cleanly could be done by forge itself. It was left out because a conflict-free rebase is exactly the case where the merge would not have failed; it would matter for pull requests that GitHub reports as behind.
- **Follow-up beads from discovered work get a spec stub.** `forge discovered` and `follow_up` rulings create bare beads. They could carry the finding's evidence as draft acceptance criteria, ready for `forge-refine`.
- **`forge migrate --all-tiers`.** Migration maps the old coder and reviewer to the standard tier only. A project that ran entirely on Codex and agy may want every tier mapped away from Claude in one step.

## For the app

- **A read model.** `events.jsonl` is append-only and complete, but an app would rather ask "what is the state of every bead now, with its cost and its open findings" in one call. `forge status --json`, `forge inbox --json` and `forge show --json` are that today; a single `forge snapshot --json` would save round trips.
- **Rotate `events.jsonl`.** Tool calls make it grow by a line each. Nothing reads further back than `forge stats --since`, so it can be rotated by month.
- **An approval log.** Every `forge decide`, `plan approve` and `done` is in the event stream; a view of "what I approved and when" is one filter away.
