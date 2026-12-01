# Design decisions

Each entry says what was decided, why, and what it replaces. Entries are numbered in the order they were made; later entries may refine earlier ones. The "Keep what works" section at the end goes through the brief's list item by item.

## Shape

**D1. One process owns a project.** `forge run` replaces the two `run.sh` loops, `reply.py`, `swap.py auto` and `ralph-auto`. It starts every session itself, so it knows which sessions are running (no process-name guessing), can route each job separately, and can treat a rate limit as a fact about a provider instead of as a failed session.

**D2. Standard library only at run time.** Configuration is `tomllib`, HTTP for Telegram and the Ollama check is `urllib`, the CLI is `argparse`, the live view is plain ANSI. Development needs `pytest`, `ruff` and `mypy`. Fewer dependencies means `forge` starts fast inside a session (agents call it several times per bead) and has nothing to break.

**D3. Python 3.13 is the floor**, pinned in `.python-version` so that the tests run on the oldest version the brief allows.

**D4. State that other tools read lives in bd; forge-only state lives in `.forge/state/`.** The `loop:`, `round:` and `tier:` labels, the assignee, the status and the notes are in bd, where existing watchers and the human look. Findings, rulings, cost records and limit state are JSON files under `.forge/state/`, which is ignored by git. A bead's base branch and its gate override (used by planned child beads) are bd metadata, so that a lost `.forge/state/` does not lose routing.

## State machine and bd

**D5. One atomic `bd update` per transition, no `bd set-state`.** `bd update <id> --remove-label loop:coding --add-label loop:review --assignee Alice --status in_progress --append-notes "..."` changes label, assignee, status and note in one write. loop-engineering used `bd set-state`, which needs one call per dimension plus separate calls for assignee and notes, and creates a closed child bead of type `event` for every change (the sandbox project has hundreds). The labels are identical, so existing beads and watchers read correctly. The history of transitions that the event beads gave is kept in `.forge/state/events.jsonl` instead, where `forge stats` reads it.

**D6. Transitions are data.** `states.py` holds one table: from-state, action, role, to-state, assignee, status, round change, note. `forge` subcommands and the dispatcher both go through it, and an action that is not in the table for the bead's current state and the caller's role is refused with a message that names the state. This replaces the prose table in `loop/README.md` and the test that checked the prompts against it; prompts no longer describe states at all.

**D7. A new `judge` state.** The judge is a separate job with its own route, so the dispatcher needs to see "review finished, rulings pending" in the bead itself. Tools that do not know the value show it as an unknown `loop:` label, which is harmless.

**D8. The gate runs inside `forge handoff`.** The coder's handoff command runs the gate in the worktree and refuses to hand off when it fails, printing the tail of the output. The same session can then fix the problem, which is far cheaper than a new session or a review round that only reports "the gate fails". The second failure promotes the tier (D20). loop-engineering asked the coder to run the gate and the reviewer to run it again; forge runs it at handoff and once more on the merged tree (D24), both in code.

**D9. Broken main is verified by code.** `forge block "<what fails>"` runs the gate on the base commit in the merge worktree. Only if the base really fails does forge find or create the `broken-main` bug bead, add the dependency and set `blocked`. If the base passes, the command says so and the coder carries on. The agent no longer needs the ten-step broken-main procedure.

**D10. Notes stay append-only and keep their old markers** ("Review round N started", "Returned to <coder> after review round N", "Decision from <human>", "Session cost: …"), because the human and existing tools read them. Nothing in forge routes on note text.

## Sessions

**D11. Wall-clock watchdog in a thread, process group per session.** `subprocess.Popen(start_new_session=True)` gives the session its own group; the watchdog compares `time.time()` with the start (a monotonic clock stops while the Mac sleeps, which is the lpe-k08 bug) and sends INT, then KILL after a grace period, to that recorded group only.

**D12. `--max-turns` and `--max-budget-usd` on every Claude session**, from per-role defaults in `forge.toml`. `--max-turns` is not in `claude --help` on 2.1.332 but the CLI accepts it (checked: it reports "argument missing" when given none). The result subtypes `error_max_turns` and `error_max_budget_usd` count as "no progress", not as crashes.

**D13. A session that ends without a state command is "no progress".** The next session for the bead gets a brief that says so. Two in a row promote the tier; at the top tier the bead is parked for the human. Three crashed sessions in a row on one bead park it and send one Telegram message. This replaces the Phase 0 resume routing in the prompts.

**D14. The prompt is: session brief, role prompt, project facts.** The brief includes the bead's spec, so a session does not spend turns on `bd show`, `bd state`, `git status` or working out which branch it is on. Role prompts are under 6 KB and describe good work, boundaries and the few `forge` commands; a test enforces the size.

**D15. Claude Code sessions do not load the project's hooks or run `bd prime`.** forge passes its own settings with `--settings` and `--setting-sources user`, and those settings set `disableAllHooks`, so a `SessionStart` hook that prints the bd workflow (which contradicts "change state only through forge", and cost turns in every old session) does not run. `CLAUDE.md` still loads; its interactive section tells a forge-started session to skip it.

## Safety

**D16. Sandbox plus deny rules instead of "permissions off and nothing else".** Each Claude session gets a generated settings file: sandbox enabled, `allowUnsandboxedCommands: false`, `autoAllowBashIfSandboxed: true`, writes allowed in the worktree (the cwd), the shared `.git` directory, `.beads` and `.forge/state`; network limited to what the project lists; deny rules for `~/.ssh`, shell profiles, `~/.claude*`, `~/.config`, `~/.local/bin`, LaunchAgents and `forge.toml`; and `blockWritesOutsideWorkingDirectories`. The sandbox confines Bash and its children; the deny rules and the working-directory rule confine the file tools, and deny rules hold in bypass mode. The permission mode stays `bypassPermissions` because the session is unattended and local models cannot use auto mode. Codex runs with `--sandbox workspace-write` and the same writable roots; agy runs with `--sandbox`. A project can set `sandbox = "off"` per engine if a toolchain cannot run sandboxed, and `forge doctor` reports it.

**D17. Sessions get an allow-listed environment.** The runner builds the environment from a short list (PATH, HOME, locale, terminal, uv and Python variables, the engine's own variables, `FORGE_*`, `BEADS_ACTOR`) plus anything the project lists in `forge.toml`. `TELEGRAM_*`, `GH_TOKEN`, `GITHUB_TOKEN`, API keys and everything else never reach a session. loop-engineering removed `TELEGRAM_*` and passed everything else.

**D18. No session needs `GH_TOKEN`, even in `pr` mode.** The brief allows `GH_TOKEN` in `pr` mode as the one exception. forge goes further: pushing the branch, opening the PR, and posting the review comment are deterministic, so the dispatcher does them, from the coder's summary and the structured findings. The allowed remote actions per role are a table in `remote.py`, checked in code. If a project needs a session to call `gh`, `pass_gh_token = true` restores the exception.

## Routing

**D19. Tiers are labels; the routing table is configuration.** `tier:trivial|standard|hard` on the bead, `[routing.<tier>.<role>]` in `forge.toml`. A missing tier is suggested by a cheap classifier session and written back as a label with a note, so the human can see and change it. The judge and planner have one route each, independent of tier.

**D20. Promotion is automatic and recorded.** Two gate failures at handoff, two no-progress sessions, or a failed review round move the bead up one tier (a label change, a note, an event). A local model therefore gets at most one attempt at a bead before a stronger model takes over. At `hard` there is nowhere to go: the bead is parked with the evidence.

**D21. Local engine = Claude Code with a different environment.** The `claude-local` engine is the Claude adapter plus the `ai-study` recipe (base URL, token `ollama`, every model variable, context size, `CLAUDE_CONFIG_DIR`). Before dispatching to it forge calls `/api/version` and checks `/api/tags` for the model; if the PC is down it runs the optional `connect_command`, and if that fails it routes the job to the `standard` coder and says so once per outage (log and Telegram). `ralph-auto` never fell back to the cloud; forge does, because promotion already bounds what a trivial bead can cost, and a stuck queue was the larger problem. Set `local.fallback = "wait"` to get the old behaviour.

**D22. On a rate limit: wait by default, fall back if configured.** `[rate_limits] on_limit = "wait" | "fallback"` and an ordered fallback list per role. Waiting sleeps until the parsed reset time (in short wall-clock steps, so a sleeping Mac wakes correctly). Usage thresholds (85 % of the 5-hour window, 95 % of the week, from `swap.py`) make forge switch before the limit when a fallback exists.

## Review

**D23. Findings are structured and the policy is code.** The reviewer returns findings with file, line, severity, what goes wrong, evidence and the spec line relied on. Code decides what happens next: P1 and P2 never block; a P0 without evidence or without a spec reference is downgraded to P1 with the reason recorded; in round 2 and later a finding may block only if it names an unfixed round-1 blocking finding or points at lines changed since the reviewed commit of the previous round. Everything else goes to the non-blocking list.

**D24. The judge runs only when something would block**, once per round, before anything returns to the coder. It rules per finding: `blocks`, `not_blocking`, `follow_up`, `spec_question`. Follow-ups become open, unassigned beads labelled `forge:follow-up`, so no agent starts them until the human assigns them. A spec question escalates to the human with the judge's one-paragraph question; confirmed blocks from the same round wait with it and reach the coder together with the answer.

**D25. Round 2 failures go to a stronger coder, not to the human.** loop-engineering escalated every failed round 2 (21 of 54 beads). In forge a failed round promotes the tier and returns the bead; only a spec question, or a bead that still fails at `max_rounds` (default 3), reaches the human.

**D26. Human decisions become precedents.** `forge decide <bead> "<text>"` (or a Telegram reply) writes the "Decision from <human>" note, routes the bead, and, when the bead was escalated (so the decision is a ruling on review findings), appends one line to `.forge/precedents.md`: the `--rule` text if given, otherwise the decision text itself, cut at a sentence end. The first design asked a cheap model to compress the decision into a rule; that was dropped, because it made a human command slow and dependent on a model, and the human can reword the file at any time. The judge reads the whole file. forge does not commit the file; the merge preconditions ignore `.forge/` the way they ignore `.beads/`. `forge precedents seed` writes ten general rules drawn from the 38 decisions in the evidence.

**D27. Reviewer output is read from three places, in order:** a findings file submitted with `forge findings submit`, the `structured_output` of the result event (Claude `--json-schema`, agy `--json-schema`), or a fenced JSON block in the final message (for `codex exec review`, which returns prose). If none parses, the review "did not run": one retry, then the bead is parked with a "Review not run" note.

## Merging

**D28. Trial merge in a merge worktree, real merge in the primary.** In `local` mode the queue takes one bead at a time, merges it into a detached copy of `main` in the merge worktree and runs the gate there. If that passes and `main` has not moved, it runs `git merge --no-ff` in the primary checkout after the old preconditions (on `main`, no modified tracked files outside `.beads/` and `.forge/`). A conflict or a failing gate on the merged tree sends the bead back as `rebase`. A broken `main` can then only come from a commit made outside forge.

**D29. A rebase that does not change the diff skips review.** After `forge handoff` from `rebase`, code compares the patch of the branch before and after (`git range-diff` equivalence by patch id). Unchanged means back to the merge queue; changed means a review of the same round.

**D30. `pr` mode closes beads itself.** For beads in `merge`, the dispatcher asks `gh pr view --json state` on its slow poll; when the PR is merged it closes the bead, sets `done`, and fast-forwards the primary checkout if it is clean. The human only approves and merges on GitHub.

## Planning

**D31. Children carry their own gate.** A planned child's gate is its contract tests plus lint, stored in bd metadata, because the full gate cannot pass on the epic branch until every child is done. The full gate runs at the integration review and at the merge into `main`.

**D32. Children merge into the epic branch without a model review.** That is the point of contracts: the failing tests are the spec. One integration review on a strong model at the end reads the joins, which is where the evidence says the real bugs were.

## Wake on change

**D33. Three wake sources and a slow poll.** A session ending sets an event in the dispatcher. Every state-changing `forge` command touches `.forge/state/wake`. The dispatcher also watches the modification time of bd's database files, which change when the human edits a bead with `bd` directly (a read touches them too; a spurious wake costs one `bd list`). Checking these is a `stat` call every two seconds. A full poll every two minutes is the fallback. This replaces the 30-second poll-and-sleep.

## Routing, continued

**D37. The `fw` engine is a profile of the Claude adapter.** `engine = "fw"` runs Claude Code through the `fw` launcher (`fw --model M -- <claude arguments>`), as loop-engineering did. A model is required (the config check says so), `fw --model M --check` runs before the first session on the route and again every ten minutes while it fails, and the cost is estimated from the price table, because Claude Code prices a Fireworks session as if it ran on Anthropic's models. The first version of this document dropped `fw`; it is back because nothing loop-engineering could do should be lost.

**D38. `/simplify` is a per-tier option, off by default.** With `simplify = true` under `[routing.<tier>]`, the coder's brief on that tier asks for `/simplify` before the handoff (Claude Code engines only). The default stays one self-review read in the same session, because four subagents on every bead was one of the measured costs.

**D39. Usage decides routing only when there is somewhere to go.** forge reads the same usage sources as `swap.py auto` (and adds what its own sessions report), and avoids a provider at 85 % of its 5-hour window or 95 % of its week, but only when `on_limit = "fallback"` and a fallback for the role is usable. With `on_limit = "wait"` there is nothing to switch to, so the sources are not even read. `swap.py` also moved a role when coder and reviewer shared a provider; forge does not, because each tier's routes are chosen on purpose in `forge.toml` (the hard tier already reviews on a second model family).

**D40. A changed engine does not inherit the old engine's model.** In `forge.toml`, setting only `engine` in a route table clears the model that the default route had; setting only `effort` or only `model` keeps the rest. A model name belongs to its engine.

**D41. A manual override outranks an automatic swap, but not a hard limit.** `forge route set` (and the presets of `forge route menu`) write the human's own choice to `.forge/state/routes.json`; it replaces the routing-table entry from the next job on. forge does not swap away from that choice because its provider is nearly full: the human chose it knowing the usage figures `forge route` shows. If the provider is at its limit, though, the job cannot run there at all, so forge uses the configured fallback (or waits), and says each time that it is routing around the override. `forge route` shows, for every role and tier, the route in effect and whether it comes from forge.toml, an override or an automatic detour.

## Integrations

**D42. State changes are reported from the event stream.** The dispatcher follows `events.jsonl` from where it was at start-up and hands every `state_changed` event to the Telegram notifier. A change made by an agent's `forge handoff`, by the human's `forge decide` in another terminal, or by forge itself is therefore reported the same way, and the old before-and-after snapshot of bd is gone. Escalated, parked and plan-review are decision messages (sound, force-reply, recorded in `sent.jsonl`); a reply becomes `forge decide` (or plan approve/reject). The reply reader runs as a thread inside `forge run`, behind the same single-reader lock, so there is no second process to start.

**D43. Telegram's chat and sender are separate settings.** A message is accepted only when both the chat id and the sender id match; the sender id defaults to the chat id (a private chat) and can be set on its own (`TELEGRAM_USER_ID`) for a group.

**D44. `forge watch` is plain ANSI, no Rich.** The live view and the full-screen mode draw with escape codes and recompute the terminal size on every draw. It follows the event stream, so one watcher shows every slot; `--file` still replays a single session log, including old loop-engineering logs.

**D45. `forge init` commits exactly what it wrote.** See `docs/notes/bd-init-makes-a-commit.md`.

**D46. The judge evaluation is labelled by hand.** `docs/evidence/judge-eval-labels.jsonl` marks 56 of the 163 findings as "the human said fix" (27) or "the human accepted it" (29), from the 38 decision texts; findings no decision speaks about are left out. `forge eval judge` reports agreement, both kinds of error, and cost, under a spend cap. It also says what it cannot show: the evidence has no specs or diffs, and the shipped precedents were written from the same decisions.

## Coming back after a restart, and skills

**D47. A launchd agent per project, with no secret in it.** `forge service install` writes `~/Library/LaunchAgents/com.forge.<project>.plist`: run at load, restart after a crash but not after a clean exit, output to `~/Library/Logs/forge/<project>.log`, and the `PATH` of the shell that installed it (launchd gives a process almost none). Tokens are never written there; if the project has an `.envrc`, the agent starts forge through `direnv exec`, as the old loop did. `forge run --service` exits cleanly when a `forge run` you started by hand already holds the project, so that launchd does not start it again every 30 seconds.

**D48. `forge layout` finds its panes by name, and the names are in Herdr's saved layout.** Each pane is renamed to a stable name (`forge-run:<project>` and so on), so a second run reuses what exists and creates only what is missing. `herdr-app ls` does not show a pane's name (it prints `"name": null` for a renamed pane); the name is the block title in `~/.local/state/herdr-core/default/docs.json`, which is also where the restore-spaces script reads it. `space.new` and `tab.new` answer with a terminal, so the new pane is looked up in the listing. Both facts were read off the real Herdr without creating anything there. How Herdr lists an ended terminal is still unknown, so for the pane that matters there is a second signal: a `forge-run` pane while no `forge run` holds the project's lock is reported, and `--restart` replaces it.

**D49. Skills ship inside the package and are linked, not copied.** `forge skill install` makes one symbolic link per skill in `~/.claude/skills`, so the skills stay current with forge. It never replaces or removes a folder that is not its own link. `skills/` at the top of the repository is a link to `src/forge/skills/`.

## Checks that stop waste early (milestone 9)

**D50. The checks run where the mistake is cheapest to fix.** A secret, a failing gate and tests that do not test the change are all caught inside `forge handoff`, where the coder's own session can still fix them; the merge queue and the push repeat the secret scan as a second line. The spec check runs before a bead's first session is paid for. Mutation testing and the gate on a moved base branch run in the background in the merge slot, because they use the merge worktree and must not overlap a merge.

**D51. The secret scan reads every commit of the branch, not the net diff.** A secret that one commit adds and a later one deletes is still in the history that gets merged or pushed. No message, note or event ever contains the value: only the file, the line and the kind. A scan that cannot run (git fails) refuses the handoff, merge or push instead of passing. The newest 200 commits are read one by one; a longer branch also gets its net diff scanned. The generic rule (a quoted value assigned to a name ending in password, secret, token or api key) asks for a value that looks generated: it must hold a digit or mixed case, so plain words and resource paths pass. `forge:allow-secret` on the line, or `[secrets] allow`, is the way out for a fixture.

**D52. A gate failure is believed after one rerun.** A failing gate is run once more (`[flaky] rerun`). If the second run passes, the tests that failed the first time go on `.forge/flaky.json`, the gate counts as passed, and the event says which tests were flaky. This also applies to the check of the base branch, so a flaky test can never file a broken-main bug. One rerun, never more: a test that fails twice is a failure.

**D53. "Tests first" is proved on the base commit.** forge checks out the base in a temporary worktree, adds only the branch's new or changed test files, and runs them: they must fail. That is a property of the result, which is what can be checked; forge does not look at the order of commits. The project's setup command runs in that worktree first, so that the tests fail for what the base lacks and not for a missing environment. A test file that was only moved is not a new test. The default is to report it (`[tests] first = "warn"`), because some beads have no such tests for good reasons.

**D54. Lessons and precedents are two files with two readers.** `.forge/precedents.md` holds the human's rulings and is read by the judge. `.forge/lessons.md` holds one mechanical line per finding the judge confirmed and is read by the coder, newest 20 by default. Lessons are written without a model call (the finding's title and the judge's reason), so they are plain rather than polished; the file is meant to be edited.

**D55. Budgets are estimates in one shared ledger.** Every real session appends its estimated cost to `~/.local/state/forge/spend.jsonl`, whichever project it ran for. A bead over `per_bead_usd` is parked for the human; a day or account cap makes forge wait until local midnight; a warning goes out at 80 %. Separately, a hard bead does not start while its provider's 5-hour window is nearly full: it would be the session most likely to be cut off halfway.

**D56. Pause, drain and stop are states in a file.** `forge pause` and `forge drain` write `.forge/state/control.json`; the dispatcher reads it on every pass. Paused: no new session starts, running ones finish, merges continue. Drain: the same, and `forge run` exits once nothing is running, clearing the flag. `forge stop` is a drain; `forge stop --force` signals the dispatcher, which interrupts its sessions as Ctrl-C does. It signals only while a `forge run` holds the project's lock: the pid in the lock file is not proof of anything once that run has died, and a stopped run erases it. Under launchd a stop on purpose is a clean exit, so the service does not start forge again half a minute later. Quiet hours mute the sound of every message and, if asked, hold new sessions.

**D57. The base branch is gated when something other than forge moved it.** forge's own merge was gated on the exact commit that landed, so it is not run twice. Any other new commit on the base (yours, or a pull request merged on GitHub) gets one gate run in the merge worktree; a failure files the broken-main bug at once and tells you with sound. A gate that times out or cannot run is neither a pass nor a failure: forge says so once and does not try that commit again. The same holds for a mutation run that breaks: it is recorded as an error for that commit and the merge goes on, because a broken check must not hold every merge behind it.

**D58. `forge.toml` is re-read when it changes.** Before each pass the dispatcher compares the file's modification time; a changed file that loads replaces the settings for the next job, and one that does not load is reported and ignored. The old loop re-read its prompt and overlay before every session, and people relied on that.

**D59. A worktree's path means the project.** `forge.toml` is committed, so every worktree holds a copy. A command typed inside a worktree, or `--project <worktree>`, resolves to the main checkout of that repository: one state folder, one lock, one dispatcher. Without this, `forge run` typed in a worktree would have started a second dispatcher on a second, empty state folder.

**D60. Sessions get no MCP servers or connectors by default.** The first real run showed a session's tool list holding the user's claude.ai connectors (Google Drive, Docs, Sheets, Slides). The sandbox confines the shell and the file tools; a connector call goes around it, and permissions are bypassed in a session. forge now passes `--strict-mcp-config` and refuses the tools that reach other sessions, cloud agents, the phone and design files. `[sandbox] mcp = true` turns the servers back on for a project that needs one. Checked on a real session: its tool list then holds no `mcp__` tool.

**D61. The shipped precedents cover the "fix" rulings too.** The first real `forge eval judge` showed the judge blocking 6 of 27 findings the human had sent back, and citing the shipped precedents as its reason: they had been written from the "accept as is" rulings only. The seed file now also holds what the "fix" rulings show (accepted-then-crashing values, hangs and lost replies in device and transport code, regressions). In-sample agreement went from 57% to 66%. The eval gained `--specs DIR` so the judge sees each bead's real spec, read from that project's tracker.

**D62. A session gets only the tools its role needs.** Measured with `scripts/measure-prefix.sh`: a Claude Code session sent about 22,000 tokens of tool and skill descriptions before forge's brief, on every turn. `--tools` per role (`[tools]` in forge.toml) cuts that to about 7,600 for a coder, 7,100 for a reviewer and, with a short system prompt in place of Claude Code's own, 1,700 for the judge and the classifier. `--disable-slash-commands` added nothing once the Skill tool was gone; `--bare` needs an API key and cannot use the Max login. With the same tool list, sessions in different worktrees read each other's cached prompt. Codex sessions ignore the user's config file (plugins, MCP servers) and keep the user's model: 19,500 to 15,200 tokens per request. `[engines.claude] lean = false` and `[engines.codex] lean = false` give the old behaviour. On the smoke test a standard bead went from $0.30 to $0.15 and the local coder from 76 s to 36 s.

**D63. The clean-checkout gate before a merge stays.** The plan was to skip it when the merged tree is the one the coder's handoff gated. It is kept: the handoff gate runs in the coder's worktree, where a file the coder forgot to commit still exists, and the trial merge is the only gate on a clean checkout. forge already skips the gate on the base after its own tested merge. The time comes back in stage 3 by starting the trial gate while the review runs.

**D64. The reviewer reads the precedents and the confirmed lessons.** They set the severity it proposes ("a finding of a kind ruled not blocking is P1 or P2; still report it"), so fewer findings reach the judge only to be thrown out. Filtering stays with the judge.

**D65. A finding blocks when a test proves it.** The judge was asked to predict the human, and on unseen beads no model did that better than chance; the human then said many of the old rulings were a click on the assistant's recommendation. So opinion is no longer what blocks. The reviewer attaches a new test file to a P0; forge runs it on the reviewed commit and on the commit the change started from (`src/forge/repro.py`). Passes on the base and fails here: the finding blocks, no judge. Fails on both: a follow-up bead. Cannot run on the base (new behaviour): the judge rules, with the proof in front of it. No test, or a test that does not fail: listed, not blocking, unless the reviewer says why no test can show it (`UNTESTABLE:`). The coder gets the test with the finding; from round 2 forge runs its own copy, so an edited test does not count, and when the kept tests pass the round ends with no reviewer session. `[review] require_repro = "warn"` or `"off"` gives the earlier behaviour; `repro_command` is the command for one test file.

**D66. `forge bench` measures against planted defects, not past rulings.** One defect per merged ticket, on a line the ticket added, that the ticket's own tests catch and the rest of the suite does not; those test files are removed from what a model sees. A finding describing the defect is true of that tree and false of the clean one. It scores opinion judges, panels of them, and a verifier that must write a failing test.

**D67. What the 20-pair test decided.** Evidence is the first judge: a verifier that had to write a failing test was right on 39 of 40 items on Sonnet and on Codex, with no unsound proof, where opinion judges blocked 16-18 of 20 real defects and 0-2 of 20 false claims. So the design of D65 stands, and three ideas are dropped: a panel of opinion judges as the main mechanism (three judges agreed on a false claim), a "does the spec say so" gate on proofs (it rejected over half of the sound ones), and an expensive model in the judge's seat (Haiku matched Opus). The judge that remains rules only on what a test cannot settle. Which provider it runs on should follow usage headroom, with one rule: not the coder's family.

**D68. A scheduler spreads the work over the subscriptions.** The user's aim: the most work done before any limit is hit. For each provider forge computes the room left for the time left, in the tighter of the 5-hour and weekly windows (1.0: on pace to use the window up exactly as it resets). A coder, reviewer or judge job moves to the provider with the most room when that beats the table's provider by the margin (25%); nearly full and limited providers are left out, so work moves instead of waiting. The check of a bead never runs on the provider that coded it while another has room (`cross_check`), which brings back the provider separation of `swap.py auto`. The planner, the classifier, the local model and manual routes stay put. The 20-pair test is the licence: Codex, Gemini and every Claude model did the checking job equally well.

**D69. What the first real multi-bead run showed.** A coder parked the first bead after 15 seconds because the spec named an example that was not there; the question was exact and cost $0.08. bd could not take its lock file inside the sandbox (now a writable path).

**D70. A tester writes the tests before the coder starts.** On the tiers in `[tests] tester` (standard and hard), the first session on a bead is a tester (`Tess`): it turns each acceptance criterion into tests that fail now, commits them on the bead's branch, and stops. forge records the files and their blob ids. The coder is shown them as the definition of done and `forge handoff` refuses a branch on which one differs; a test that contradicts the spec is a reason to park, not to edit. With the scheduler the coder runs on another provider than the tester when one has room. No new state: the bead is in `coding` throughout, and a bead a coder has already worked on is not sent back for tests. A tester that writes nothing twice lets the coder start without.

**D71. The shipped precedents no longer come from the old rulings.** Those rulings were anchored by the assistant's recommendations. In the first real run a precedent written from them made the judge block a finding about scores of 1e308 that the reviewer itself called unrealistic. The seed file is now ten neutral rules; a project's own rulings are added below them.

**D72. Results of the first real multi-bead run** (`~/projects/gradebook-trial`, six beads, 2026-11-30). All six merged; 121 tests pass and the command line gives the right answers by hand. 21 sessions, $2.55 estimated plus three Codex and Gemini sessions without a price. Three beads had a second round, and each second round was passed by forge's kept copy of the reviewer's test, with no second review. Found and fixed: `codex exec review` refuses a prompt with `--base` (reviews are a plain exec now); a first confirmed finding promoted the fix to Opus (promotion now from the second failed round); bd's lock file was outside the sandbox. The scheduler sent a review to Gemini because Claude had written the code.

**D73. The app is one local page over the commands, with a planning chat.** `forge ui` serves a single screen: a panel per agent, a board of the beads, what needs the human, usage and spend, and a chat with a planning helper. It reads what `status`, `inbox`, `stats`, the usage windows and the event stream already give, and its changes call the same actions as the commands, so the command line and the page cannot drift apart. It listens on 127.0.0.1 only and a change needs the page's token. The helper is a resumed Claude Code session acting for the human (it may create, assign and plan beads when told to) without the tools to edit files.

**D74. Every project gets a GitHub repository, and merges are pushed.** `[ship] github = "private"` (the default): `forge init` creates the repository with `gh` when the person is logged in, and says how to add it later when not. `[ship] push = true`: in local mode the base branch is pushed after each merge. A push failure is an event, never a reason to hold or undo a merge. Nothing public is created unless asked for.

**D75. A decision by the human unlocks the tests written first.** When the coder parks a bead because a tester's test contradicts the spec, the human's answer goes to the coder, who must then be able to change that test. On a "fix" decision the guard on that bead's tester files is lifted and the brief says the decision comes first.

**D76. A Codex session gets the parts of the git folder a commit writes.** The first Codex coder on a real bead wrote the code, passed the tests and could not commit: Codex's sandbox refuses a writable root that is itself a `.git` folder ("Unable to create .../index.lock: Operation not permitted"). The old loop ran Codex with no sandbox at all. forge keeps the sandbox and lists the worktree's own git folder and the shared `objects`, `refs` and `logs` instead. Checked with `codex sandbox` (no model) and then with a real bead that Codex coded, committed and handed off.

**D77. A question comes with answers to click.** The user asked for it, in place of typing every answer. An agent that stops to ask (`forge park`) must give two to four complete answers (`--option`), and may name the one it would pick and why; a question without any is refused unless the agent says it has none (`--open`). A bead forge stops by itself gets the answers that fit its reason (try again, a stronger model, accept the work, drop it, allow more money). An answer is an outcome, so picking it does something. The user chose to see the agent's pick with its reason: these are questions about what to build, where a suggestion helps and a wrong click costs little. The first real question, from a tester on a spec that contradicted itself, came with two complete answers and a reasoned pick within ten seconds.

**D78. The tester and the coder are told every answer the human gave, with its question.** Found on that same run: the human answered the tester's question, and the next tester session asked it again, because only the coder's brief carried decisions, and only the last one. Each decision is now kept with the question it answered and shown to both.

**D79. A follow-up is filed complete, and the human rules on it with one click.** "Assign it" failed on the screen because forge filed follow-ups without criteria or a tier, which its own spec check refuses. A follow-up now carries numbered criteria, its scope, a tier and the test that proved the finding. The user chose to be asked each time: "Fix it" hands it to a coder, "Not worth it" closes it, and either call is kept as a ruling for the judge. A test asserts that every bead forge files passes forge's own check.

**D80. A bead can be dropped.** "Drop this bead" closes a bead that waits on the human and merges nothing; its branch stays. Before, the only ways out of a stopped bead were to fix it or to accept it.

**D81. Merged work does not wait on the human.** The user wants forge to stop only for questions. The screen no longer lists merged beads to tick off; they are in the Done lane, and one with reviewer notes carries a mark until it is opened. The `accept` state stays for the command line.

**D82. The planning helper may get work going, and nothing else.** On a real run the helper wrote a bead, the user said "assign it", and forge refused: every session counted as an agent. The helper now runs under its own role, which may assign, plan, set a tier and file a follow-up for the person. Answering questions, accepting work and stopping forge stay the person's own.

**D83. One app for every project, and it restarts itself after an update.** `forge app` lists the projects forge knows (`~/.forge/projects.json`, written by `init`, `migrate` and the app), creates new ones from the page, keeps `forge run` alive where Start was pressed, and shows the setup checks. Processes that kept running old code cost an hour in the trial: the app now notices that forge's code changed, says so, and on "Restart" lets running sessions finish, starts the runs again and replaces itself on the same port. A page served by an older forge says how to restart it.

**D84. A cheaper model gets the first try at a standard bead.** Measured (BUILD_LOG.md, "Stage 6"): the same six standard beads in two projects, all on Claude. With Haiku as the first coder every bead passed its first review, as with Sonnet, and each arm's code passed all of the other arm's tests (453 and 509). A bead cost $0.20 against $0.27, and the coding sessions took four times as long (435 s against 104 s for the six). The plan's rule was "the default only if it is cheaper without more failed rounds", so `[routing] ladder = "haiku"` ships on. It applies only when the tests were written first, so that a failed try is found by running them, and only when the coder would run on that provider anyway: it never pulls work back from Codex or Gemini. A failed gate, a failed first round or sessions that do not finish move the bead to the tier's own coder. Six textbook-sized beads are thin evidence, and no cheap try failed, so the move up has run in tests only.

**D85. The coder is the smallest part of a bead's cost.** The same measurement: of $0.27 for a standard bead on Sonnet, the tester is $0.11, the reviewer $0.08 and the coder $0.08. With Haiku coding, the tester and the reviewer are 94% of the cost. The next saving is in those two, not in the coder. The assumed costs in `forecast.py`, which the page shows for a project with no history, were about ten times too high and now hold the measured means.

**D86. A project says how its proving tests are named and run.** The first project that was not Python (ESP-IDF firmware in C++) showed two fixed assumptions: the reviewer was told to name a proving test `test_review_*.py`, and a work folder was set up with `uv sync`. `[review] repro_name` is now a template, and `forge init --no-uv` writes an empty set-up command. Everything else the project needed was already a setting (`[tests] command`, `[review] repro_command`, `[sandbox] extra_write`).

**D87. A proving test that cannot be run proves nothing.** A reviewer's test for C++ built only while the defect was there; no fix could make it pass, forge's kept copy "failed" every round, and the bead circled until it asked the human. Round 2 is settled by the kept tests only when every one of them runs on the new commit. Otherwise a reviewer session decides, and is told which tests could not run.

**D88. Gemini is asked for its usage once per machine, at most every 30 minutes.** Every start of `agy` signs in, and the user got a stream of sign-in notices: each forge process and each project asked on its own, and the app's setup check started every tool every five minutes per project. The reading is shared through `~/.forge/usage-agy.json`, a failed probe is remembered as long, the app's setup check runs once per project and on demand, and it never starts `agy`.

**D89. More money for a bead resumes it where it stopped.** The per-bead cap was reached between a handoff and its review; "allow more" would have sent finished work to a coder. A bead that was waiting for review goes back to the reviewer.

## Ready for an app

**D34. The CLI is a thin front end on a library.** Every command is a function that takes a `Project` and returns a dataclass; `forge.cli` parses arguments and prints the result as text or, with `--json`, as JSON. The brief's later goal is a desktop or web app, which then imports the same functions or runs the same commands. A test checks that every subcommand accepts `--json` and prints valid JSON.

**D35. One structured event stream.** `.forge/state/events.jsonl` is append-only and carries everything a live view needs: session started and ended (with cost), tool calls, state changes, findings, rulings, promotions, rate limits, merges. `forge watch`, `forge stats` and Telegram reports read it too, so there is one source instead of one per consumer. Tool calls are in it (one short line each) because a UI that shows "what is the agent doing now" needs them and the raw engine logs differ per engine.

**D36. No state only in memory.** The dispatcher writes `.forge/state/run.json` (slots, running sessions with pids, current waits) whenever it changes, and rebuilds its picture from bd and `.forge/state/` at start. Stopping and restarting `forge run`, or opening a second front end, loses nothing. Front ends talk to a running dispatcher through bd and the wake file, not through a socket, so there is no protocol to keep compatible.

## Keep what works (the brief's list)

| Item | In forge |
|---|---|
| Sleep-proof wall-clock watchdog; kill only by recorded process group | Kept (D11). |
| Retries on bd's single-writer lock | Kept in `BdTracker`: every call retries with back-off; a read failure is "bd unavailable", never "no work". |
| Append-only bead notes | Kept (D10); forge only ever uses `--append-notes`. |
| The broken-main bug bead | Kept, verified by code (D9). |
| Merge preconditions in the primary checkout | Kept, plus the trial merge (D28). |
| `ScheduleWakeup` / `CronCreate` disallowed in `-p` sessions | Kept in the Claude adapter. |
| watch.py: three event formats, bead detection, "est." cost from `prices.json` | The three parsers move into the engine adapters and are shared by the runner, `forge watch` and `forge stats`. Estimates stay labelled "est.". Bead detection from commands is no longer needed for forge's own sessions, because the log header names the bead; it is kept for `forge watch --file` on old logs. |
| Telegram: chat id and sender id must both match; `sent.jsonl`; atomic offset file; single-reader lock; 409 back-off | Kept. The private-chat assumption is fixed: `chat_id` and `user_id` are separate settings, and `user_id` defaults to `chat_id`. |
| swap.py usage sources; never interrupt a busy session | Kept in `usage.py` (D22). "Busy" is now exact (D1). The interactive `menu` and `set` commands are gone: the route for each job comes from `forge.toml`, and editing that file is the way to change it. |
| update.sh: all checks before any change; interactive-section markers | Kept in `forge update`. The markers become `<!-- BEGIN/END FORGE INTERACTIVE -->`; `forge migrate` replaces the old `LOOP INTERACTIVE` block. |

### Things that no longer apply

- **`harness-files` and copying the harness into each project.** forge is an installed tool, not files copied into `.loop/`. Drift detection compares the forge version recorded in the project at `init`/`update` time with the running version, and checks the rendered interactive sections.
- **`LOOP_*` environment switches.** Everything is in `forge.toml`.
- **`/simplify` with four subagents on every bead.** The coder prompt asks for one self-review pass in the same session, sized to the diff. `/simplify` is still available: `simplify = true` under `[routing.<tier>]` asks for it on that tier (D38).
- **`queue.sh`.** `forge status` shows the queue for every role, and the dispatcher prints it at start.
- **The reviewer's acceptance-evidence table as a hand-written PR section.** The reviewer still reports evidence per acceptance criterion, as structured data; the PR comment is rendered from it.

### Known gaps from the brief

| Gap | Fix |
|---|---|
| `loop.toml` was never wired in | `forge.toml` is the only source; nothing reads `KEY=` lines. |
| swap.py decides "busy" from process names | D1. |
| Shell functions duplicated between run.sh and lib.sh | One Python package. |
| Defaults disagree between layout.sh and run.sh | One set of defaults in `config.py`; `forge layout` only starts `forge run` and `forge watch`. |
| The Telegram check assumes a private chat | Separate `chat_id` and `user_id`. |
