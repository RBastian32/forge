---
name: forge-status
description: Show what forge is doing in this project: the queue, the running agent sessions, what waits for the person (questions, plans, pull requests, merged work), usage limits and cost. Use it when the person asks "what are the agents doing", "what's running", "is anything waiting for me", "how much did that cost", "why is nothing happening", or wants to answer a question an agent asked.
---

# Show the state of forge, and what waits for the person

The goal: in a few lines the person knows what is running, what is stuck, and what only they can do. Lead with what waits for them.

## Look

- `forge inbox`: everything that waits for the person, each with the command that answers it: questions about the spec, parked beads, plans to review, pull requests to merge, merged work to look over, and suggested follow-up beads.
- `forge queue`: the running sessions, the queue per role, usage limits and waits. `forge status` is the queue alone.
- `forge show <bead>`: one bead's timeline: sessions, findings, rulings, cost and commits.
- `forge stats`: cost per bead, tier and role, review rounds, how often the judge and the person disagreed.
- `forge route`: which model each role runs on now, and how full each provider's usage window is.
- `forge doctor` when something looks broken.

Summarise; do not paste raw output unless asked. Say plainly when nothing is waiting.

## If nothing is happening

Check in this order: is `forge run` running (`forge service status`, or the run pane)? Is forge paused (`forge queue` says so)? Is a provider at its limit (`forge route`)? Is every open bead waiting for the person (`forge inbox`) or unassigned (`forge status`)?

## Acting for the person

Do these with the person, one at a time, after they have decided:

- A question or a parked bead: `forge decide <bead> "<their answer>"`. Start the answer with "accept" to take the work as it is; anything else goes to the coder as the decision. Their answer becomes a precedent the judge follows later, so keep it in their words.
- A plan: `forge plan show <epic>`, then `forge plan approve <epic>` or `forge plan reject <epic> "<what to change>"`.
- Merged work: `forge findings list <bead>` shows the findings that did not block; `forge followup <bead> <finding>` turns one into a bead; `forge done <bead>` accepts the work.
- Switching models: `forge route menu`, or `forge route set <role> <model>`.
- Stopping new work: `forge pause`, and `forge resume`.

Do not decide for them, and do not start or stop `forge run` without asking.
