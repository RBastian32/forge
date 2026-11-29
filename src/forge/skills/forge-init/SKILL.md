---
name: forge-init
description: Set a project up for forge, the multi-agent coding suite (a coder, a reviewer, a judge and a planner working through beads). Use it to start forge in a new or existing repository, to move a loop-engineering project (.loop/) to forge, or when the person says "set up forge", "bootstrap this project" or "start the agents here". It replaces the dev-env-setup skill.
---

# Set a project up for forge

The goal: the person ends with a project where `forge run` can start work, and they know the two or three things to do next. Do the steps with them; do not hand them a list of commands.

## Find out first

Ask only what you cannot see:

- **Which directory?** Default: the current one.
- **A new project, or one that already runs the old loop?** If `.loop/project.md` or `.loop/loop.toml` exists, it is a loop-engineering project: use `forge migrate` (below), not `forge init`.
- **The bead prefix** (2 to 12 lowercase letters or digits, for example `sbx`) and **the person's bd name** (the human who decides and approves).
- **Ship mode.** `pr` for any repository more than one person works in: forge opens pull requests and the person merges them; it needs the GitHub account the agents act as. `local` for a repository with one user: forge merges into `main` itself.

## A new project

Run `forge init <dir> --prefix <p> --human <name> --mode pr|local [--github-account <account>]`. It checks everything before it changes anything, then sets up git, uv with ruff and pytest, bd, `forge.toml`, the precedents file, the interactive section of `CLAUDE.md` and `AGENTS.md`, and the worktrees. Read its output to the person: every step is listed as done, skipped or failed.

Then run `forge doctor` and go through anything it marks as a problem. A warning about Telegram or the local model is fine to leave for later.

## A loop-engineering project

Run `forge migrate` in the project. Without `--apply` it changes nothing: it says what it read from `.loop/` and what it would write. Show that to the person. When they agree, stop the old loops, run `forge migrate --apply`, then `forge doctor`. `.loop/` is left in place; it can be deleted once forge runs well.

## Before the first run

- Open `forge.toml` with the person and fill in `[project] facts`: the paths, the stack, and anything a newcomer to the code would trip over. Keep it short; every session reads it.
- `forge route` shows which model does what. The defaults: trivial beads on the local model, standard on Sonnet, hard on Opus with a Codex review.
- Starting it: `forge run` in a terminal, `forge layout` for a Herdr space with the run, watch and queue panes, or `forge service install` to have it start at login.

Then offer to refine the first bead (the forge-refine skill). forge only starts beads that are assigned and specified.

## Boundaries

Do not write code for the project's beads, and do not start `forge run` without asking: it starts model sessions that use the person's plan.
