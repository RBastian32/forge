# Build forge: a multi-agent software development suite

## Why this exists

I'm a college student (bd name `skipbastian`, GitHub `RBastian32`) who runs a coding loop on my own projects. Today it lives in `loop-engineering` (clone `https://github.com/RBastian32/loop-engineering`, branch `feat/multi-engine-model-swap`): `run.sh` starts headless Claude Code, Codex or Antigravity sessions. A coder agent (Ralph) implements one bead (a task in the `bd` issue tracker) at a time. A reviewer agent (Alice) reviews it, and I approve merges. It works, but it uses too much of my plan's limit, it's slow, and it spends most of its effort on review rounds that don't matter.

You are the owner and long-term maintainer of this new codebase, and its design is up to you. Build `forge` in this repository (it will live at `~/forge` on my Mac) as its replacement: one Python tool that plans, codes, reviews, judges and ships work through beads, and that spends model usage where it changes the result. `docs/evidence/` holds the measurements this brief is based on. Read it before you design anything.

## What the evidence says (details in docs/evidence/sandbox-metrics.md)

1. **Rate limits are not handled.** 223 of 775 coder sessions were only the reply "You've hit your 5-hour limit · resets 10:20pm". The result event has `is_error: true`. The loop started a new session every 30 seconds and wrote a $0 cost note to the bead each time. See docs/evidence/rate-limit-session.jsonl.
2. **Review rounds are the biggest cost.** 35 of 54 beads needed a second round, and 21 were escalated to me. I overruled the reviewer ("accept as is") in 20 of 37 decisions. A bead that bounced cost the coder about 3× more than one that passed in round 1. Most blocking findings were edge cases outside what the spec asked for: 0–2 FPS, unusual canvas sizes, a black colour override, missing feed fields. Round 2 mostly raised *new* findings instead of checking the round-1 fixes.
3. **Turns, not tokens, drive cost.** Sessions hit the prompt cache well, but run 20–30+ turns. The agents spend turns on bookkeeping that code could do: Phase 0 resume routing, location checks, `bd` state changes, notes and handoffs. The prompts are 24–28 KB of step-by-step procedure.
4. **Self-review is heavy.** The coder's `/simplify` starts four subagents on every bead, even a ten-line change.
5. **Local models need truly easy work.** Qwen 27–30B coding broad firmware beads collected 3–14 failed findings per bead.
6. **Joins between parts are where real bugs hide.** The worst real bugs were mismatches between two modules (a provider and a screen disagreed on what a field means; a cache was filled but never read).

## What to build

These are the decisions we have already made. How you implement them is up to you, and if you find a better way to reach the same goal, take it and write down why in docs/DECISIONS.md.

### Shape
- A Python 3.13+ package managed with `uv`, with a `forge` CLI, `ruff`, `pytest` and type checking. Keep dependencies few; stdlib plus `tomllib` covers most of it.
- **One configuration file**, `forge.toml`, per project (it replaces `project.md` `KEY=` lines and `loop.toml`). It is validated with clear error messages, and it renders the short project facts that the prompts need.
- **Deterministic work is code; judgment is a model.** The dispatcher, the state machine, routing, retries, rate-limit waits, cost records, notes, handoffs and merges are Python. Model sessions only do what needs judgment: plan, code, review, judge.

### The dispatcher (replaces the two `run.sh` loops)
- One long-running `forge run` process for a project. It decides the next job from the bead states, picks the role, tier, engine, model and effort, starts the session in the right worktree, and enforces the wall-clock timeout (process group plus a wall-clock watchdog, because the Mac sleeps), `--max-turns` and `--max-budget-usd`.
- It prepares each session: it runs the resume checks itself and puts a short **session brief** at the top of the prompt (bead, state, round, branch, worktree, base, gate command, confirmed findings to fix). Agents never re-derive this.
- Agents change state only through `forge` subcommands (for example `forge handoff`, `forge park "<why>"`, `forge findings submit <file>`, `forge block <bug>`), which update bd state labels, the assignee, notes and the git branch in one step and refuse invalid transitions. Keep the bd label scheme (`loop:<state>`, `round:<n>`) so that existing beads and watchers still read correctly.
- **Rate limits:** detect a limit reply (from the stream-json result, for every engine), parse the reset time, do not count it as a session or write a cost note, send one Telegram message, and either sleep until the reset or move the job to a fallback engine from the config. Port the idea behind `loop/swap.py` (usage-based auto-swap).
- Wake on change instead of polling every 30 s where bd allows it, with a slow poll as the fallback.
- **Parallel coder slots:** N coder worktrees from a pool, with a merge queue in `local` mode (merge one at a time; on conflict, send the bead back for a rebase). `pr` mode keeps today's rules: the agents comment, and I approve and merge.

### Roles and prompts
- Roles: **planner, coder, reviewer, judge**, plus the interactive "refine" helper section for `CLAUDE.md`/`AGENTS.md` (orient the person, refine and assign beads, don't implement).
- Prompts are short and goal-first, under about 6 KB each: what good work looks like, the boundaries, and the `forge` commands to use. No phase checklists or end-state lists; the code enforces those. The coder still writes tests first, changes only what the bead needs, kills only processes it started, and never writes in the primary checkout.
- The coder's self-review is one pass in the same session, scaled to the size of the diff. No four-agent `/simplify` on every bead.

### Review that stops on what matters
- The reviewer writes **structured findings** (with `--json-schema` on Claude Code; a JSON file on other engines). Each has: file and line, severity, what goes wrong, evidence (a test, a repro or the exact input), and the spec line it relies on.
- Severity: **P0** breaks the spec or an acceptance criterion, a realistic bug in normal use, a weakened or deleted test, a failing gate, or scope creep. **P1** a real edge case inside the spec's supported range. **P2** outside the supported range, or a situation that can't really happen. Only P0 blocks on its own.
- **Round 2 may block only on** round-1 findings that weren't fixed, or on bugs the fix introduced. The code checks this; new round-2 findings become non-blocking automatically.
- **The judge** (default Opus 5.5, medium effort) runs once whenever the reviewer proposes any blocking finding, before anything goes back to the coder. It reads the bead's spec, the findings, the coder's disputes, the relevant diff hunks (not the whole diff) and the project's **precedents file**. It rules on each finding: blocks, doesn't matter, follow-up bead, or spec question. Only spec questions reach me.
- **Precedents:** `.forge/precedents.md` records my past rulings as short rules ("unusual canvas sizes aren't blocking unless the spec names them"). Each new decision of mine (terminal or Telegram) adds to it. Seed it from docs/evidence/findings-and-decisions.jsonl.
- Non-blocking findings go into one list that I see at merge, with a one-step way to turn any of them into a follow-up bead.

### Routing by difficulty
- Each bead has a tier label: `tier:trivial`, `tier:standard` or `tier:hard`. I set it when I refine; a cheap classifier (Haiku 5.5, or the local model) suggests one when it's missing.
- A routing table in `forge.toml` maps (role, tier) to engine, model and effort. Defaults:
  - trivial: coder on local qwen3.8:27b; review is the gate plus one quick pass
  - standard: coder on Sonnet 5.5 at medium effort; one reviewer pass
  - hard: coder on Opus 5.5 at high effort; full review from a second model family (`codex exec review`)
- **Promotion:** a bead that fails the gate twice or fails a round moves up a tier automatically, so a local model never burns several rounds.
- **Local engine:** Claude Code pointed at Ollama on my PC through the Mac tunnel on `localhost:11436`, the recipe in `~/.local/bin/ai-study` (a copy is in docs/evidence/local-engine/): `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN=ollama`, every `ANTHROPIC_*_MODEL`, `CLAUDE_CODE_MAX_CONTEXT_TOKENS=65536`, `CLAUDE_CONFIG_DIR=~/.claude-local`, `--permission-mode bypassPermissions` (auto mode doesn't work on local models). Check the endpoint before dispatching; if the PC is down, route to the cloud tier and say so once.
- Engines behind one adapter interface: build the command, parse the event stream into common events (tool call, result, cost, usage, rate limit), read structured output. Claude Code (cloud and local), Codex and agy from day one.

### Planning and decomposition
- `forge plan <epic>` (Opus 5.5 or Fable 5.2) decides whether an epic splits cleanly. If it does, it writes child beads with **contracts**: interfaces, data formats and failing tests committed on an epic branch. Then workers (often cheap tiers) make the tests pass in parallel slots, each piece gets only the gate, and one **integration review** on a strong model checks the joins at the end. If it doesn't split cleanly (shared state, timing, firmware), it stays one bead on a strong tier.
- I review the plan before workers start, the same way I refine beads today.

### Observability and measurement
- Session logs as JSONL per session, with one cost record per real session (not per rate-limit reply). Port `watch.py`'s live view (`forge watch`) and its summary.
- `forge stats`: cost per bead, tier and role; review rounds; judge rulings and how often I overrule; promotions; rate-limit wait time; turns per session.
- `forge eval judge`: replay docs/evidence/findings-and-decisions.jsonl through the judge and report how often it agrees with my rulings. Make it run with a spend cap; I'll run it on my Mac.

### Setup and integrations
- `forge init` replaces `bootstrap.sh`: git, uv, ruff, pytest, `bd init`, worktrees, `forge.toml`, and the interactive sections of `CLAUDE.md` and `AGENTS.md`. Also `forge update` (with drift detection like today's harness version stamp), `forge doctor` (tools, bd, gh account pin, SSH account check, Ollama tunnel, Telegram), and `forge layout` on the current `herdr-app` CLI (`herdr-app do space.new / tab.new / pane.split ...`; the old `herdr` CLI that layout.sh uses is gone).
- Telegram: port `notify.py` and `reply.py` (state-change reports, timeouts, repeated failures, loop stop, replies to decision messages that become notes and assignments). Keep the rule that `TELEGRAM_*` variables never reach an agent session.
- GitHub `pr` mode: keep the pinned account (`gh auth token --user`, SSH greeting check), the list of allowed remote actions per role, and the quoted-heredoc Markdown for PR bodies and comments.
- `forge migrate`: turns an existing `.loop/` project (project.md or loop.toml, bead states) into a forge project. Write it and test it on a copy; don't run it on a real project.

### Keep what works
docs/evidence/feature-inventory.md lists the features and hard-won fixes in loop-engineering (37 test files and over 300 tests). Clone and read loop-engineering itself as well. Keep each of these, or write down in docs/DECISIONS.md why it no longer applies:
- the sleep-proof wall-clock watchdog, and killing only by a recorded process group
- retries on bd's single-writer lock; append-only bead notes; the broken-main bug bead; the merge preconditions in the primary checkout
- `ScheduleWakeup`/`CronCreate` disallowed in `-p` sessions
- watch.py's parsing of three event formats (Claude stream-json, `codex exec --json`, agy), its bead detection, and its cost estimates from `prices.json`, always labelled "est."
- Telegram: messages accepted only when both chat id and sender id match; the `sent.jsonl` record of decision messages; the atomic offset file; the single-reader lock; the 409 back-off
- swap.py's usage sources (Claude rate-limit events and the herdr usage cache, Codex session `rate_limits`, `agy -p /usage`) and its "never interrupt a busy session" rule
- update.sh's all-checks-before-any-change rule, and the interactive-section markers in CLAUDE.md/AGENTS.md

Known gaps to fix rather than copy:
- `loop.toml` was never wired into run.sh or the Telegram scripts.
- swap.py decides "busy" from process names; the dispatcher knows its own sessions.
- Shell functions are duplicated between run.sh and lib.sh.
- Defaults disagree between layout.sh and run.sh.
- The Telegram check assumes a private chat.

Ralph has run on local Qwen models through a tunnel on port 11435. Copies of the relevant files from my Mac are in docs/evidence/local-engine/, because loop-engineering itself has no local-model support.

### Safety of unattended sessions
Today every engine runs with permission checks turned off. Keep the sessions unattended, but narrow what they can reach: use Claude Code's sandbox and a settings file with deny rules (as `~/.claude-local/settings.json` does for the local model), confine each session to its worktree plus the bd database, and never pass secrets (`TELEGRAM_*`, other tokens) into a session's environment. `GH_TOKEN` is the one exception, and only in `pr` mode.

### Where this is going: a full app
I want forge to become a full app eventually: a desktop or web interface where I can see every agent, bead, review and cost live, refine and assign beads, answer judge questions, and approve merges without a terminal. Don't build the app now. Build the CLI so that an app can sit on top of it later without a rewrite:
- Keep the core (state machine, dispatcher, routing, engines, findings, stats) in a library with a clean Python API. The CLI is one thin front end on it, and an app will be another.
- Give every command a `--json` output, and have the dispatcher write a structured event stream (session started, tool call, state change, finding, ruling, cost, rate limit) that a UI can follow live.
- Keep all state in bd and in files under `.forge/`, never only in the memory of one process, so that a second front end can read it.
- Write down in docs/ARCHITECTURE.md how an app would connect: what it reads, what it calls, and which actions need my approval.

## Where you run, and boundaries
- You run in a cloud session while I'm travelling, so I can't answer questions. My Mac paths (`~/loop-engineering`, `~/projects/sandbox`, `~/.local/bin`, `~/.claude-local`) don't exist where you are. Clone loop-engineering from GitHub to read it, and use the copies in `docs/evidence/` for the rest. Keep the Mac paths as configurable defaults in the code, because forge will run on my Mac.
- Work on the branch `build/forge` of this repository. Commit at the end of each milestone and push that branch, so the work survives if the session pauses at a usage limit. Don't push to `main`, don't open or merge pull requests, and don't push to any other repository. I'll review and merge when I'm back.
- Tests must not call real models. Use fake engine binaries that replay stream-json fixtures. Use a real `bd` in a temporary directory if you can install it; if not, a fake `bd` that follows its CLI contract.
- No real model calls during the build. The local model isn't reachable from the cloud. Leave the live smoke test and `forge eval judge` ready to run, with spend caps, and write in docs/BUILD_LOG.md the exact commands I should run on my Mac. Retrying a failed or busy tool call is fine and needs no approval.
- If you reach a usage limit, commit and push what you have, write in docs/BUILD_LOG.md where you stopped, and continue from there when the session resumes.

## How to work
- Start by reading the evidence and loop-engineering, then write docs/ARCHITECTURE.md (modules, state machine diagram, data flow) and docs/DECISIONS.md. Then build in milestones that each end with passing tests and a commit:
  1. config, bd wrapper, state machine and the `forge` state subcommands
  2. engine adapters, fake engines, the dispatcher with watchdog, rate-limit handling and cost records
  3. the role prompts, the session brief, structured findings, the round-2 rule, the judge and precedents
  4. tiers, routing, promotion and the local engine
  5. planning/decomposition, parallel slots and the merge queue
  6. Telegram, watch, stats, eval, init/update/doctor/layout/migrate
  7. an end-to-end test: a sample project in a temp directory runs a trivial bead and a standard bead through plan → code → review → judge → merge on fake engines. Prepare a real smoke run with a spend cap for me to run on my Mac
  8. (added 2026-11-29, after milestones 1-7) three features that keep forge a true successor to loop-engineering:
     - **8a. Switching models without editing forge.toml** (swap.py's `menu` and `set`, which I use). `forge route` shows the effective route for each role and tier and where it came from (forge.toml, a manual override, or an automatic swap). `forge route set <role>[.<tier>] <spec>` and `forge route clear [<role>]`; specs are swap.py's shortcuts (opus, sonnet, codex, gemini/agy, local, with -high/-med/-low) or `engine:model@effort`. `forge route menu` gives numbered presets like swap.py's seven pairings. Overrides are stored under `.forge/`; the dispatcher applies them from the next job and never interrupts a running session. All of it goes through the library API and has `--json`. Automatic swapping on usage stays: decide the precedence between a manual override and an automatic swap, write it in DECISIONS.md, and make the dispatcher always say when it routes around my override because a provider is limited.
     - **8b. Coming back after a restart.** `forge service install|uninstall|status` installs a per-project launchd agent that starts `forge run` at login and restarts it if it crashes, with logs in ~/Library/Logs/; the keep-awake setting still applies. `forge layout` must be safe to run again: it rebuilds missing Herdr panes and reuses existing ones. My `/restore-spaces` skill will call it after a reboot; that skill lives outside this repo, so don't edit it, and write the exact change it needs in BUILD_LOG.md. Test with a temporary HOME and fake `launchctl` and `herdr-app` binaries; install nothing on the real Mac during the build.
     - **8c. A Claude Code skill for forge** (replaces the dev-env-setup skill). Ship skills in the repo (for example `skills/forge-init`, `skills/forge-refine`, `skills/forge-status`), plus `forge skill install|uninstall` that links them into ~/.claude/skills. forge-init sets up a project. forge-refine refines a bead with me: description, design, numbered acceptance criteria, the supported ranges (canvas sizes, frame rates and similar, so out-of-range edge cases aren't blocking), the tier, and dependencies; then it assigns the bead; it never implements. forge-status shows the queue, what is running, and what waits for me. Keep each SKILL.md short and goal-first. Test installation into a temporary HOME only.
     - After milestone 8, write docs/ROADMAP.md listing these ideas as "proposed, not decided": a lessons file the coder reads, a check that new tests fail on the old code, mutation testing for hard beads, spec checks before assigning, flaky-test handling, a gate run on main after each merge, context packs, budgets per bead/day/account, a dry run with a cost forecast, one inbox for me, a timeline per bead, pause/drain/quiet hours, and a secret scan before push.
  9. (added 2026-11-29, after milestone 8; this replaces the "proposed, not decided" roadmap line in item 8) **the research features**, all built:
     1. A lessons file the coder reads every session. Each finding the judge confirms becomes a short rule, so the same mistake doesn't come back. Separate from the judge's precedents.
     2. Proof that the tests came first: the new tests must fail on the base commit and pass on the branch.
     3. Mutation testing for `tier:hard` beads (for example mutmut), with surviving mutants reported as findings.
     4. A spec check before a bead can be assigned: numbered acceptance criteria, a tier and supported ranges are required.
     5. Flaky-test handling: rerun a failing test once, keep a list of known flaky tests, and never file broken-main on a test that passes on rerun.
     6. A gate run on main after each merge, filing the broken-main bead right away if it fails.
     7. Context packs: before a session, list the files the bead probably touches and the related tests.
     8. Budgets per bead, per day and per account, shared by all projects on the Mac. Heavy beads wait for the limit reset, and there is a Telegram warning before a budget runs out.
     9. `forge run --dry-run` with a cost forecast from past stats.
     10. One inbox for me: `forge inbox` plus Telegram, covering merges to approve, spec questions, plans to review and suggested follow-ups.
     11. `forge show <bead>`: a timeline of sessions, findings, rulings, costs and commits.
     12. `forge pause`, a drain mode and quiet hours.
     13. A secret scan on the diff before any push or merge.
     Then write docs/ROADMAP.md only for ideas found along the way.
  10. **Nothing lost: a parity check** (above all, forge must lose no loop-engineering feature). Add docs/PARITY.md, a table that maps every loop-engineering feature to the forge feature, command or test that covers it. Use docs/evidence/feature-inventory.md, the 37 test files, every run.sh switch, every swap.py command, watch.py's modes and queue.sh. Where DECISIONS.md says something "no longer applies", keep the ability even if the mechanism changes:
     - Port the `fw` engine back as an engine profile (Claude Code against Fireworks, model required, `fw --check` at start).
     - Keep `/simplify` available as a per-tier option in forge.toml. Default it off, but don't remove it.
     - Every `LOOP_*` switch needs an equivalent in forge.toml or a CLI flag. `queue.sh`'s view, including `--watch` and blockers, must be covered by `forge status`.
     - If anything truly can't be kept, write why in PARITY.md and in docs/QUESTIONS.md.
     Add a test that fails if PARITY.md has a row without a forge equivalent. Check off the table at the end of milestone 9 and report the result.
- Establish a way to check your own work early and run it after each milestone. A fresh-context verifier subagent beats self-review.
- You may give self-contained modules to subagents on `claude-sonnet-5-5` to save my usage. Give each one the context it needs, check its work, and keep the design decisions yourself.
- Keep docs/BUILD_LOG.md: one short entry per milestone (what was built, test count, what is left). Record lessons in docs/notes/, one lesson per file.

# Finishing work
Please avoid stopping while you still owe work I asked for. Be persistent and do not stop unless needed. Carry on with work that does not depend on my answer. You may meet ordinary obstacles like errors, timeouts, locked files, empty results or failing tools. Diagnose them first, and when they are not real blockers, work through them (wait and retry, fix the request, use another tool) rather than stopping. If something is a real blocker, such as one of the boundaries above, leave it alone, say plainly what it is, and continue with everything else. If a design question truly needs me, write it in docs/QUESTIONS.md with your recommended answer, assume that answer, and keep going.

Before reporting progress, audit each claim against a tool result from this session. If tests fail, say so with the output; if a step was skipped, say that.

# Communicating clearly
Write for an intelligent but low-context reader who hasn't seen your tool calls or files. Put the outcome first: what works, how to try it, then what is left and what you need from me. Use plain words and full sentences, and don't use terms you made up during the work.
