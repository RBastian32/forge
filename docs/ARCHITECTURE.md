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
| `ui.py`, `data/ui.html` | `forge ui`: the app's screen (agent panels, bead board, needs-you cards, usage, planning chat), a local web page over the same data the commands give. |
| `github.py` | A GitHub repository per project (`forge init`, `forge github`) and the push after each merge. |
| `repro.py` | Runs the test a reviewer attached to a finding, on the reviewed commit and on the base, and rules from the result; keeps the test for the coder and for round 2. |
| `rulings.py` | The findings the human ruled on (`.forge/rulings.jsonl`) and the lookup of the most similar ones for the judge. |
| `bench.py`, `benchbuild.py` | `forge bench`: planted defects from a project's merged tickets, and scoring of judges, panels and a test-writing verifier against them. |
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
| `records.py` | `.forge/state/sessions.jsonl` (one cost record per real session), `events.jsonl` (the structured event stream a UI can follow) and `run.json` (what is running now). |
| `api.py` | The library surface: the `Project` context and the functions behind every command. The CLI and a future app are both thin front ends on it. |
| `telegram/` | `notify.py` and `reply.py`, ported, running inside `forge run`. |
| `watch.py`, `stats.py`, `evaljudge.py` | The live view and summary, the statistics, and the judge replay. |
| `setup/` | `init`, `update`, `doctor`, `layout`, `migrate`. |
| `cli.py` | The `forge` command: argument parsing and printing only. Every command has `--json`. |
| `routes.py` | `forge route`: the route in effect per role and tier, manual overrides, the presets. |
| `service.py`, `skillcli.py`, `skills/` | The launchd agent that brings `forge run` back after a restart; the Claude Code skills and their installer. |
| `secretscan.py`, `testsfirst.py`, `flaky.py`, `speccheck.py` | The checks around a handoff and a start: secrets in the diff, proof that new tests fail on the base, one rerun of a failing gate with a list of flaky tests, and the spec a bead needs before it starts. |
| `contextpack.py`, `lessons.py` | What the coder's brief adds from the project itself: the files a bead probably touches, and one line per finding the judge confirmed before. |
| `mutation.py` | Mutation testing for the tiers that ask for it; survivors become non-blocking findings. |
| `spend.py`, `forecast.py` | The shared ledger and the budgets; the cost forecast of `forge run --dry-run`. |
| `inbox.py`, `showbead.py`, `control.py` | Everything that waits for the human in one list; one bead's timeline; pause, drain and quiet hours. |
| `usage.py`, `evaljudge.py`, `watch.py`, `queueview.py`, `stats.py`, `eventscli.py` | Usage per provider; the judge replay; the live views and the statistics. |

## Files in a project

```
<primary checkout>/
  forge.toml                 the one configuration file (committed)
  .forge/
    precedents.md            the human's rulings as short rules (commit it when you like)
    lessons.md               one line per confirmed finding; the coder reads it
    flaky.json               tests that failed once and passed on a rerun
    version.json             the forge version this project was set up with
    state/                   runtime state, ignored by git
      sessions.jsonl         one record per real session (cost, turns, outcome)
      events.jsonl           the event stream: sessions, tool calls, state changes, findings, rulings, costs, limits
      run.json               what the dispatcher is running now (slots, sessions, waits)
      beads/<id>/            findings-r<n>.json, rulings-r<n>.json, disputes, summary
      limits.json            per-provider limit state
      telegram/              sent.jsonl, offset, reply.lock
      wake                   touched by every state command to wake the dispatcher
      control.json           pause and drain
      routes.json            manual route overrides (forge route set)
      main.json              the last base-branch commit that was gated
    logs/<session>.jsonl     the raw event stream of each session, with a header line
<primary>-forge/             worktrees (configurable; migrate reuses existing ones)
  coder-1/ coder-2/ ...      the coder slots
  review/ review-2/ ...      detached worktrees for reviews and rulings
  merge/                     the trial-merge worktree (detached)
```

Each project sets `slots.coder` (default 2) and `slots.reviewer` (default 1). A review or ruling takes one free review slot. The first keeps the name `review` and path `worktrees.reviewer`. Additional checkout paths append `-2`, `-3` and so on to that path. The merge queue still owns a single checkout.

With `slots.dynamic`, the dispatcher expands the two pools up to `slots.max_coders` and `slots.max_reviewers` (defaults 8 and 4). Setup creates only the initial checkouts. Git metadata records ownership of the extra ones on first use. Branch switches and merge cleanup share a short lock. Trial gates run outside it.

A pair is keyed by task ID. The dispatcher prefers the last slot for that role and falls back to any free one. The briefs load role-specific summaries from the task directory, without resuming a provider session from a reused checkout. New writers wait for claimed tasks with overlapping declared paths. Standalone tasks record merged blocking dependencies reachable from the base as `integration_inputs`. Their reviews use the integration route with those commits in the brief. Planned epics retain their aggregate review.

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

Rounds: the round goes up by one each time a bead enters `review` from `coding` or `returned`. A rebase keeps the round. The round is never reset; `review.max_rounds` counts the rounds since the human's last decision on the bead.

## One bead, start to finish

1. **Pick.** The dispatcher lists open and in-progress beads, orders them by priority, and finds a job for each free slot. A bead without a `tier:` label is classified first (a cheap session suggests a tier; the suggestion is written as a label and a note).
2. **Route.** `routing.py` maps (role, tier) to engine, model and effort. It skips a provider that is rate-limited or nearly full when a fallback is configured, and it checks the local endpoint before sending a trivial bead to the PC.
3. **Prepare.** The dispatcher checks out the bead's branch in a free coder worktree (creating `feat/<slug>-<id>` from the base on first use), and writes the session brief: bead, spec, state, round, tier, branch, worktree, base, gate command, the confirmed findings to fix, the latest human decision.
4. **Code.** The coder session works test-first and ends with `forge handoff`. That command runs the gate in the worktree. A pass moves the bead to `review`. A first failure prints the output so the same session can fix it. A second failure promotes the tier and ends the attempt.
5. **Review.** The reviewer session returns structured findings (Claude: `--json-schema`; others: a JSON file given to `forge findings submit`). Code applies the severity policy and the round-2 rule. With no proposed blocking finding, the bead goes straight to merge.
6. **Judge.** If the reviewer proposed any blocking finding, the judge runs once. It gets the spec, the findings, the coder's disputes, only the diff hunks the findings point at, and the precedents. Each finding is ruled `blocks`, `not_blocking`, `follow_up` or `spec_question`. Blocks go back to the coder (and the tier goes up). Follow-ups become unassigned beads. Only a spec question reaches the human.
7. **Merge.** `local`: the merge queue does a trial merge and runs the gate in the merge worktree, then merges into `main` in the primary checkout with `--no-ff`, closes the bead and assigns it to the human with the list of non-blocking findings. `pr`: code pushes the branch, opens or updates the PR, posts the review as a comment, and waits for the human to merge.
8. **Record.** Every real session appends one cost record and one "Session cost:" note. A rate-limit reply does neither.

## The checks along the way

A bead passes these in order; each is code, and each stops the bead at the cheapest point.

| When | Check | If it fails |
|---|---|---|
| Before the first session | The spec: a description, numbered acceptance criteria, the supported ranges (`[spec]`) | Parked for the human with what is missing; no session is paid for |
| Before any session | Budgets (per bead, per day, per account) and, for hard beads, a usage window that is nearly full (`[spend]`) | Parked (bead budget) or forge waits (day, account, window) |
| In `forge handoff` | A secret in any commit of the branch (`[secrets]`) | Refused; the same session fixes it |
| In `forge handoff` | The gate, run once more if it fails (`[flaky]`) | First failure: the session fixes it. Second: the tier is promoted |
| In `forge handoff` | New tests fail on the base commit (`[tests]`) | Reported to the reviewer, or refused when required |
| After review | The severity policy and the round-2 rule; then the judge | Returned, escalated, or passed |
| Before the merge | Mutation testing, for the tiers that ask for it (`[mutation]`) | Survivors are added as non-blocking findings |
| At the merge | A second secret scan; the gate on the merged tree | Parked, or sent back for a rebase |
| When the base branch moves | The gate on the new commit, unless forge's own merge produced it | The broken-main bug is filed at once |

## Planning an epic

`forge plan <epic>` starts a planner session on a strong model. It decides whether the epic splits cleanly. If not, the epic stays one bead on the `hard` tier. If it does, the planner commits the contracts (interfaces, data formats, failing tests) on an epic branch and returns child beads, each with its own gate command (its contract tests). The human reviews the plan (`forge plan show`, `forge plan approve`). Then the children run in parallel coder slots with the epic branch as their base; each child gets only its gate, and merges into the epic branch through the merge queue. When all children are merged, one integration review on a strong model checks the joins, and the epic branch merges like any bead.

## Sessions and the watchdog

Each session is a child process in its own process group. A watchdog thread compares the wall clock (not a monotonic timer, which stops while the Mac sleeps) with the start time; past the limit it sends INT to the recorded group, then KILL after a grace period. forge kills only groups it started and recorded. The event stream is written to `.forge/logs/<session>.jsonl` after a header line that names the engine, model, role, bead and start time, and is parsed as it arrives.

## Rate limits and usage

A limit reply is recognised from the result event (`is_error` with a 429 or a "hit your … limit" text) and the `rate_limit_event` before it, or from the matching Codex and agy errors. It is not a session: no cost record, no bead note, no failure count. forge records the reset time for that provider, sends one Telegram message, and either routes new jobs to the configured fallback or sleeps until the reset. Usage sources from `swap.py` let forge switch before the limit is hit; a running session is never interrupted, and forge knows which sessions are running because it started them.

## Safety of sessions

Sessions stay unattended but are confined: a per-session Claude Code settings file turns on the sandbox, forbids unsandboxed commands, limits writes to the worktree, the shared git directory, the bd database and `.forge/state`, limits the network, and adds deny rules for `~/.ssh`, shell profiles and tool configuration. A session also gets no MCP server and no claude.ai connector unless `[sandbox] mcp = true`, because a connector call goes around the sandbox. A session is also started with only the tools its role needs (`[tools]`; the judge and the classifier have none), which is what keeps the fixed prompt of a session small. The environment passed to a session is built from an allow-list, so `TELEGRAM_*` and other tokens never reach it. In `pr` mode the dispatcher itself pushes, opens PRs and posts comments, so sessions do not need `GH_TOKEN`.

## How an app would connect

forge will get a desktop or web interface later. Nothing in the core assumes a terminal, so the app is a second front end beside the CLI, not a rewrite.

**The layers.** `forge.cli` only parses arguments and prints. Every command calls a function in the library (`forge.api` re-exports them) that takes a `Project` (the loaded config, the tracker and the paths) and returns a plain dataclass. The CLI prints that as text, or as JSON with `--json`. An app written in Python imports the same functions; an app in another language runs `forge <command> --json`.

**What an app reads.** All state is in bd or in files under `.forge/`; the dispatcher keeps nothing only in memory.

| To show | Read |
|---|---|
| Beads, their state, round, tier, assignee, notes | `forge status --json`, or bd directly (`loop:`, `round:`, `tier:` labels) |
| What is running now: slots, sessions, pids, routes, waits | `.forge/state/run.json`, rewritten by the dispatcher on every change |
| Everything that happens, live | `.forge/state/events.jsonl`, append-only, one JSON object per line: `session_started`, `tool_call`, `session_ended` (with cost), `state_changed`, `finding`, `ruling`, `promotion`, `rate_limit`, `merge`, `notice`. Follow it like `tail -f`, or run `forge events --follow --json`. Every event has `ts`, `type`, and `bead` and `session` where they apply. |
| One session in full | `.forge/logs/<session>.jsonl` (the engine's raw stream after a header line), or `forge watch --json` for the parsed form |
| Findings, rulings, the non-blocking list | `.forge/state/beads/<id>/`, or `forge findings list <id> --json` |
| Costs and statistics | `.forge/state/sessions.jsonl`, or `forge stats --json` |
| Precedents | `.forge/precedents.md` |

**What an app calls.** The same library functions the CLI calls: refine and assign a bead (bd), `plan`, `plan approve`, `decide`, `followup`, `done`, `tier set`, and starting or stopping the dispatcher. Each state command touches `.forge/state/wake`, so a running dispatcher reacts at once; the app never needs a socket to it.

**Which actions need the human's approval.** These are the points where forge stops and waits, and an app would show them as an inbox:

| Waiting for the human | Bead state | The approving action |
|---|---|---|
| A spec question from the judge | `escalated` | `forge decide <bead> "<answer>"` |
| A parked bead (unclear design, repeated failure, review could not run) | `parked` | `forge decide`, or reassign after fixing the cause |
| A plan for an epic | `plan-review` on the epic | `forge plan approve <epic>` (or edit the children first) |
| A pull request that passed review (`pr` mode) | `merge` | Approve and merge on GitHub; forge notices the merge |
| Merged work to look over, with its non-blocking findings (`local` mode) | `accept` | `forge done <bead>`, and `forge followup <bead> <finding>` for anything worth a bead |
| A broken base branch | `blocked` plus a `broken-main` bug | Fix or assign the bug |
| A bead whose spec is incomplete, or that is over its budget | `parked` | Fix the bead and `forge assign <bead>`; or raise the budget and `forge decide` |

`forge inbox` lists all of these, each with the command that answers it.

Everything else (routing, promotion, rate-limit waits, merges in `local` mode, follow-up beads from the judge) happens without approval and is visible in the event stream.

## Testing

Tests never call a model. Fake engine binaries replay stream-json fixtures and call the real `forge` state commands, so the dispatcher, runner, adapters and state machine are exercised end to end. Unit tests use `MemoryTracker`; cross-process tests use a fake `bd` that follows the CLI contract; a contract test runs the same checks against the real `bd` when it is installed.
