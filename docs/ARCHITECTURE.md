# forge architecture

forge is one Python package with one CLI. A single long-running process, `forge run`, owns a project: it reads the bead states, decides the next job, starts a headless model session for it, and applies the outcome. Everything that can be decided by rule is Python. A model session is started only for the four jobs that need judgment: plan, code, review, judge (plus a cheap tier classifier).

This document describes the modules, the bead state machine and the data flow. The reasons behind the choices are in [DECISIONS.md](DECISIONS.md).

## The parts at a glance

```
                 forge.toml  ─────────────┐
                                          ▼
 bd (beads) ◄──── tracker ◄──────── dispatcher ───────► Telegram (notify / reply)
   labels:          │                 │   ▲
   loop:<state>     │                 │   │ session results, wake signals
   round:<n>        │                 ▼   │
   tier:<t>         │              runner (process group, wall-clock watchdog,
                    │                 │    JSONL log, event parsing)
                    │                 ▼
                    │        engine adapters: claude · claude-local · codex · agy
                    │                 │
                    │                 ▼
                    │        a session in a worktree, sandboxed, with a prompt:
                    │          session brief + role prompt + project facts
                    │                 │
                    └──── `forge handoff | park | block | findings submit | ...`
                          (the only way a session changes bead state)
```

## Modules (`src/forge/`)

| Module | What it owns |
|---|---|
| `config.py` | The `forge.toml` schema, defaults, validation with one error per key path, and `render_facts()`, the short project facts that go into prompts. |
| `beads.py` | The `Bead` record and the `Tracker` interface. `BdTracker` drives the real `bd` CLI: JSON output, one atomic `bd update` per transition, retries on the single-writer lock. `MemoryTracker` is the in-process implementation for unit tests. |
| `states.py` | The state machine as data: every `loop` state, every allowed transition, who may make it, and what it does to assignee, status, round and notes. Pure functions; nothing here talks to bd or git. |
| `actions.py` | The state subcommands (`handoff`, `park`, `block`, `decide`, ...). Each one plans a transition with `states.py`, performs the git and gate work it needs, and applies it through the tracker in one step. |
| `gitops.py` | Git helpers: worktrees, branches, diff hunks, the merge preconditions in the primary checkout, trial merges, rebase checks. |
| `gate.py` | Runs the project's gate command with a timeout and keeps the tail of its output. Caches results per commit. |
| `engines/` | One adapter per engine behind one interface: build the command line and environment, parse the event stream into common events, read structured output. `claude.py` (cloud and local profile), `codex.py`, `agy.py`, `events.py`, `pricing.py`. |
| `sandbox.py` | Builds the per-session settings that confine a session to its worktree plus the bd database, and the scrubbed environment (no `TELEGRAM_*`, no tokens). |
| `runner.py` | Runs one session: own process group, wall-clock watchdog, INT then KILL, JSONL log with a header line, live event parsing, and a `SessionResult`. |
| `ratelimit.py` | Recognises a limit reply on every engine, parses the reset time, and keeps the per-provider limit state. |
| `usage.py` | The usage sources ported from `swap.py` (Claude rate-limit events and the herdr usage cache, Codex session `rate_limits`, optional `agy /usage`) and the thresholds that make a provider "nearly full". |
| `routing.py` | Tier labels, the (role, tier) routing table, promotion, fallback when a provider is limited, and the local-endpoint health check. |
| `brief.py`, `prompts/` | The session brief and the role prompts (planner, coder, reviewer, judge, classifier, interactive section). |
| `findings.py` | The findings schema, validation, storage per bead and round, the severity policy and the round-2 rule. |
| `judge.py`, `precedents.py` | Builds the judge's input (spec, findings, disputes, relevant hunks, precedents), applies its rulings, and maintains `.forge/precedents.md`. |
| `mergequeue.py` | `local` mode: one merge at a time, trial merge plus gate in the merge worktree, then the real merge in the primary checkout; conflicts go back for a rebase. |
| `remote.py` | `pr` mode: the pinned GitHub account, the allowed remote actions per role, PR bodies and review comments rendered from structured data. |
| `planner.py` | `forge plan`: the split decision, child beads with contracts on an epic branch, plan approval, and the integration review. |
| `dispatcher.py` | The `forge run` loop: jobs from bead states, slots, session start, outcome handling, failures, rate-limit waits, wake on change. |
| `records.py` | `.forge/state/sessions.jsonl` (one cost record per real session) and `events.jsonl` (transitions, rulings, promotions, limit waits). |
| `telegram/` | `notify.py` and `reply.py`, ported, running inside `forge run`. |
| `watch.py`, `stats.py`, `evaljudge.py` | The live view and summary, the statistics, and the judge replay. |
| `setup/` | `init`, `update`, `doctor`, `layout`, `migrate`. |
| `cli.py` | The `forge` command and its subcommands. |

## Files in a project

```
<primary checkout>/
  forge.toml                 the one configuration file (committed)
  .forge/
    precedents.md            the human's rulings as short rules (commit it when you like)
    state/                   runtime state, ignored by git
      sessions.jsonl         one record per real session (cost, turns, outcome)
      events.jsonl           transitions, rulings, promotions, limit waits
      beads/<id>/            findings-r<n>.json, rulings-r<n>.json, disputes, summary
      limits.json            per-provider limit state
      telegram/              sent.jsonl, offset, reply.lock
      wake                   touched by every state command to wake the dispatcher
    logs/<session>.jsonl     the raw event stream of each session, with a header line
<primary>-forge/             worktrees (configurable; migrate reuses existing ones)
  coder-1/ coder-2/ ...      the coder slots
  review/                    the reviewer worktree (detached)
  merge/                     the trial-merge worktree (detached)
```

## Bead states

The `loop:<state>` and `round:<n>` labels are the same scheme loop-engineering uses, so existing beads and watchers keep reading correctly. forge adds one state, `judge`, and the labels `tier:<t>`. A bead with no `loop` label that is open and assigned to the coder is new work.

```mermaid
stateDiagram-v2
    [*] --> coding: dispatcher claims a ready bead
    coding --> review: forge handoff (gate passed)
    coding --> coding: gate failed once (same session fixes it)
    coding --> coding: gate failed twice -> tier promoted
    coding --> parked: forge park, or no progress at the top tier
    coding --> blocked: forge block (code confirms main fails the gate)
    blocked --> coding: the broken-main bug closes
    review --> merge_wait: no blocking finding (local)
    review --> merge: no blocking finding (pr)
    review --> judge: reviewer proposed a blocking finding
    review --> parked: review not run
    judge --> merge_wait: every finding ruled non-blocking (local)
    judge --> merge: every finding ruled non-blocking (pr)
    judge --> returned: a finding blocks
    judge --> escalated: a spec question
    returned --> review: forge handoff (round + 1, tier promoted)
    escalated --> coding: human decides, code changes needed
    escalated --> merge_wait: human accepts as is
    parked --> coding: human answers and reassigns
    merge_wait --> accept: merged into main and closed (local)
    merge_wait --> rebase: merge conflict, or gate fails on the merged tree
    rebase --> rebased: forge handoff after the rebase
    rebased --> merge_wait: diff unchanged and gate passes
    rebased --> review: the rebase changed the diff
    merge --> done: the pull request was merged (detected)
    accept --> done: forge done
    done --> [*]
```

| `loop` value | Who sets it | Assignee after | bd status |
|---|---|---|---|
| `coding` | dispatcher at claim; code on resume | coder | `in_progress` |
| `review` | `forge handoff` by the coder | reviewer | `in_progress` |
| `judge` | code, when the review has a proposed blocking finding | judge | `in_progress` |
| `returned` | code, from the judge's rulings | coder | `in_progress` |
| `rebase` | merge queue | coder | `in_progress` |
| `rebased` | `forge handoff` after a rebase | reviewer | `in_progress` |
| `merge-wait` | code, when the review passes in `local` mode | reviewer | `in_progress` |
| `merge` | code, when the review passes in `pr` mode | human | `in_progress` |
| `accept` | merge queue, after merge and close | human | `closed` |
| `escalated` | code, from a spec-question ruling | human | `in_progress` |
| `parked` | `forge park`, or code after repeated failure | human | `in_progress`, or `open` when no branch exists |
| `blocked` | `forge block`, once code confirms the base fails the gate | coder | `open` |
| `done` | `forge done`, or code when the PR is merged | unchanged | `closed` |

Rounds: the round goes up by one each time a bead enters `review` from `coding` or `returned`. A rebase keeps the round. A decision from the human that asks for code changes resets the round to 0, as today.

## One bead, start to finish

1. **Pick.** The dispatcher lists open and in-progress beads, orders them by priority, and finds a job for each free slot. A bead without a `tier:` label is classified first (a cheap session suggests a tier; the suggestion is written as a label and a note).
2. **Route.** `routing.py` maps (role, tier) to engine, model and effort. It skips a provider that is rate-limited or nearly full when a fallback is configured, and it checks the local endpoint before sending a trivial bead to the PC.
3. **Prepare.** The dispatcher checks out the bead's branch in a free coder worktree (creating `feat/<slug>-<id>` from the base on first use), and writes the session brief: bead, spec, state, round, tier, branch, worktree, base, gate command, the confirmed findings to fix, the latest human decision.
4. **Code.** The coder session works test-first and ends with `forge handoff`. That command runs the gate in the worktree. A pass moves the bead to `review`. A first failure prints the output so the same session can fix it. A second failure promotes the tier and ends the attempt.
5. **Review.** The reviewer session returns structured findings (Claude: `--json-schema`; others: a JSON file given to `forge findings submit`). Code applies the severity policy and the round-2 rule. With no proposed blocking finding, the bead goes straight to merge.
6. **Judge.** If the reviewer proposed any blocking finding, the judge runs once. It gets the spec, the findings, the coder's disputes, only the diff hunks the findings point at, and the precedents. Each finding is ruled `blocks`, `not_blocking`, `follow_up` or `spec_question`. Blocks go back to the coder (and the tier goes up). Follow-ups become unassigned beads. Only a spec question reaches the human.
7. **Merge.** `local`: the merge queue does a trial merge and runs the gate in the merge worktree, then merges into `main` in the primary checkout with `--no-ff`, closes the bead and assigns it to the human with the list of non-blocking findings. `pr`: code pushes the branch, opens or updates the PR, posts the review as a comment, and waits for the human to merge.
8. **Record.** Every real session appends one cost record and one "Session cost:" note. A rate-limit reply does neither.

## Planning an epic

`forge plan <epic>` starts a planner session on a strong model. It decides whether the epic splits cleanly. If not, the epic stays one bead on the `hard` tier. If it does, the planner commits the contracts (interfaces, data formats, failing tests) on an epic branch and returns child beads, each with its own gate command (its contract tests). The human reviews the plan (`forge plan show`, `forge plan approve`). Then the children run in parallel coder slots with the epic branch as their base; each child gets only its gate, and merges into the epic branch through the merge queue. When all children are merged, one integration review on a strong model checks the joins, and the epic branch merges like any bead.

## Sessions and the watchdog

Each session is a child process in its own process group. A watchdog thread compares the wall clock (not a monotonic timer, which stops while the Mac sleeps) with the start time; past the limit it sends INT to the recorded group, then KILL after a grace period. forge kills only groups it started and recorded. The event stream is written to `.forge/logs/<session>.jsonl` after a header line that names the engine, model, role, bead and start time, and is parsed as it arrives.

## Rate limits and usage

A limit reply is recognised from the result event (`is_error` with a 429 or a "hit your … limit" text) and the `rate_limit_event` before it, or from the matching Codex and agy errors. It is not a session: no cost record, no bead note, no failure count. forge records the reset time for that provider, sends one Telegram message, and either routes new jobs to the configured fallback or sleeps until the reset. Usage sources from `swap.py` let forge switch before the limit is hit; a running session is never interrupted, and forge knows which sessions are running because it started them.

## Safety of sessions

Sessions stay unattended but are confined: a per-session Claude Code settings file turns on the sandbox, forbids unsandboxed commands, limits writes to the worktree, the shared git directory, the bd database and `.forge/state`, limits the network, and adds deny rules for `~/.ssh`, shell profiles and tool configuration. The environment passed to a session is built from an allow-list, so `TELEGRAM_*` and other tokens never reach it. In `pr` mode the dispatcher itself pushes, opens PRs and posts comments, so sessions do not need `GH_TOKEN`.

## Testing

Tests never call a model. Fake engine binaries replay stream-json fixtures and call the real `forge` state commands, so the dispatcher, runner, adapters and state machine are exercised end to end. Unit tests use `MemoryTracker`; cross-process tests use a fake `bd` that follows the CLI contract; a contract test runs the same checks against the real `bd` when it is installed.
