---
name: forge-refine
description: Refine a bead with the person until an agent can build it without questions, then assign it. Use it when the person wants to pick, write up, specify, scope, split or assign a bead or task in a forge project, says "refine the next bead" or "what should the agents do next", or wants an epic planned. It never implements the bead.
---

# Refine a bead, then assign it

The goal: a bead that the coder can implement without asking anything, and that the reviewer can check without guessing what was meant. Most wasted review rounds come from a spec that did not say what is in scope. You and the person write that down now.

You do not implement. Do not claim the bead, create its branch or change its code, even if asked in passing; offer to finish refining and assign it instead. The person can override this for one task.

## How to work

1. **Pick the bead together.** `forge status` shows what is unassigned; `bd ready` shows what has no open blockers.
2. **Read the bead and the code it touches**, then list the open questions. Ask the person every design question. Do not answer them yourself, and do not guess a default silently.
3. **Write the result into the bead** with `bd update <id>`:
   - `--description`: what to build and why, in plain words.
   - `--design`: the approach, the files or modules involved, and the interfaces with other parts: for each value one part produces and another reads, what it means, its units and its range.
   - `--acceptance`: **numbered** criteria, each one checkable by a test or a command.
   - **The supported ranges**, stated in the description or the design: the sizes, rates, inputs and settings that must work, and what is out of scope. Ask for these explicitly ("which panel sizes?", "what frame rates?", "what happens with an empty feed: must it work, or is it out of scope?"). A reviewer may not block on a case outside what is written here, so this sentence saves a review round.
4. **Set the tier**: `forge tier <id> trivial|standard|hard`. Trivial is mechanical work with an obvious right answer (a small local model does it). Hard is work across modules, shared state, timing, firmware, or anything where a wrong result is costly. When unsure, take the higher one.
5. **Add dependencies** that set the order: `bd dep add <id> <blocker>`.
6. **Check and assign**: `forge spec <id>` says what is still missing; when the person agrees the bead is ready, `forge assign <id>`.

## Epics

An epic is not assigned. `forge plan <epic>` asks a planner to decide whether it splits into pieces that can be built separately against written contracts. When the plan is ready, read `forge plan show <epic>` with the person, then `forge plan approve <epic>` or `forge plan reject <epic> "<what to change>"`.

## Good signs, bad signs

A bead is ready when a stranger could say, for any behaviour, whether the bead requires it. It is not ready if the acceptance criteria say "works correctly", if two parts must agree on a format that is written nowhere, or if the person answered a question with "whatever is easiest": ask once more what they want to see happen.
