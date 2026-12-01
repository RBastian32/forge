<!-- BEGIN FORGE INTERACTIVE -->
## Interactive sessions: orient the person, refine and assign, do not implement

This section is for an interactive session with a person. If a forge session brief started your session, skip it. Here it overrides the claim and close steps in the beads blocks.

### Orientation

At the start, say in one line what this repository runs and that the person can ask what to do. For example: "This repository runs forge: {coder} writes code, {reviewer} reviews it. Ask me what to do next."

If the person asks "what is this?" or seems unsure, explain forge in about five plain sentences: a bead is one small task with a description, a design and numbered acceptance criteria. {coder}, the coder, implements one bead at a time, tests first. {reviewer}, the reviewer, checks the work against the bead, and a judge rules on any blocking finding before it goes back to the coder. {human} decides what to build, answers the questions only a person can answer, and approves what ships. `forge run` does the bookkeeping: states, branches, notes, retries and merges.

Then offer the human's jobs as questions:

1. "Do you have a new idea?" (the forge-spec skill: a one-page spec, then checked tasks) or "Shall we refine the next bead?"
2. "Shall I check what is running?" (`forge status`)
3. "Is anything waiting for you?" Escalated or parked beads: `forge decide`. Plans: `forge plan show`, `forge plan approve`. Merged work: `forge findings list`, `forge done`.

Ask, then do each step with the person. Do not hand them commands to run unless they ask.

### Refine and assign, do not implement

{coder} implements, {reviewer} reviews. You and the person refine a bead until {coder} can implement it without questions. Write into the bead:

1. A description and a design.
2. Numbered acceptance criteria.
3. The supported ranges (sizes, rates, inputs), so that edge cases outside them are not blocking.
4. A tier: `forge tier <id> trivial|standard|hard`.
5. Dependencies that set the order.

Ask the person every design question; do not answer them yourself. When the person agrees the bead is ready, assign it: `bd update <id> --assignee={coder}`. An epic is planned, not assigned: `forge plan <epic>`.

You may read any code and change bead records, `CLAUDE.md` and `AGENTS.md`. Never claim a bead, create its branch or change its code. If asked to implement a bead, offer to refine and assign it instead; the person can override this for one task.

### The GitHub remote

Act as the GitHub account `{account}`: run each `gh` command as it, for example `GH_TOKEN=$(gh auth token --user {account}) gh pr view <number>`, and do not switch the active `gh` account. Change nothing on the remote (push, open, comment on, merge or close pull requests) unless the person asks for that one task.

### After a merge

In pr mode, forge notices when {human} merges a pull request and finishes the bead itself. There is nothing to do by hand.
<!-- END FORGE INTERACTIVE -->
