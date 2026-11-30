# Parity with loop-engineering

Every feature of loop-engineering, and where it is in forge. The table was made from `docs/evidence/feature-inventory.md`, the 36 test files in `loop/tests` (plus their shared helper), every `LOOP_*` switch of `run.sh`, every `swap.py` command, `watch.py`'s modes and `queue.sh`. It was checked against loop-engineering at `eaa45d2` (the commit the brief names) and against `5b450a1`, which arrived on the Mac during the build and adds `LOOP_CONFIG_FILE`, a config reload before every session and a `swap.py` that writes `loop.toml`.

How to read it: the first column is what loop-engineering does; the second is what forge does instead; the third is the test file or the command that shows it. "Kept" means the same ability, even where the mechanism changed. Two abilities are **not kept** and four defaults are different; each says why here and is listed in `docs/QUESTIONS.md` for a decision.

`tests/test_parity.py` fails if a row has no forge equivalent or no proof, if a proof names a test file or a command that does not exist, or if one of the old switches, commands, flags or test files is missing from this page.

## The loop (`run.sh`)

| loop-engineering | forge | proof |
|---|---|---|
| `run.sh AGENT PROMPT_FILE`: one loop per agent, started again and again | `forge run`: one process for the whole project; it starts each session and knows which are running | `tests/test_dispatcher.py` |
| The prompt and `project.md` are re-read before every session | The prompt is built for every session; an edited `forge.toml` applies from the next job, and one that does not load is refused with the old settings kept | `tests/test_checks.py` |
| `LOOP_CONFIG_FILE` (the `loop.toml` to read, re-read each session) | `forge.toml` in the project, or `--project DIR` on every command; reloaded as above | `tests/test_checks.py` |
| `LOOP_ENGINE` (claude, codex, fw, agy) | `engine` in `[routing.<tier>.<role>]`, or `forge route set <role> <spec>` | `tests/test_engines.py`, `tests/test_routes.py` |
| `LOOP_MODEL` | `model` in the route, or `forge route set` | `tests/test_routes.py` |
| `LOOP_EFFORT` (low, medium, high) | `effort` in the route, or a `-high`/`-med`/`-low` suffix in `forge route set` | `tests/test_routes.py` |
| `LOOP_SESSION_TIMEOUT` (default 2h; s, m, h, d; 0 = none) | `[session] timeout`, and `[local] timeout` for the local model | `tests/test_config.py`, `tests/test_runner.py` |
| `LOOP_KEEP_AWAKE` (`caffeinate -i`) | `[session] keep_awake` (on by default; each session runs under `caffeinate -i`) | `tests/test_runner.py` |
| `LOOP_STREAM_LOG` (JSONL log per session, `current.jsonl` symlink) | Always on: `.forge/logs/<session>.jsonl`, and `current-<slot>.jsonl` links to follow with `tail -f` | `tests/test_checks.py` |
| `LOOP_LOG_DIR` | `[paths] logs` | `tests/test_config.py` |
| `LOOP_SHOW_BEAD` (`bd show` of the bead between sessions) | `forge show <bead>` (its whole timeline) and `forge queue` | `tests/test_showbead.py` |
| `LOOP_OVERLAY` (another overlay file, or `none`) | `[project] facts` in `forge.toml`; leave it empty for none | `tests/test_config.py` |
| `LOOP_PRINT_PROMPT` (print the combined prompt and exit) | `forge prompt <bead> --role coder` | `tests/test_cli.py` |
| claude: `--dangerously-skip-permissions`, `--disallowedTools ScheduleWakeup CronCreate`, stream-json | The same disallowed tools; `--permission-mode bypassPermissions` with a sandbox and deny rules instead of nothing; `--max-turns`, `--max-budget-usd` | `tests/test_engines.py` |
| fw: `fw --model M -- -p ...`, model required, `fw --check` at start | `engine = "fw"`: the same command line, the model required by `forge config check`, `fw --check` before the first session | `tests/test_dispatcher.py`, `tests/test_config.py` |
| codex: `codex exec --json`, `-m`, `-c model_reasoning_effort=` | The same, with `--sandbox workspace-write` and an output schema | `tests/test_engines.py` |
| agy: `agy -p ... --output-format stream-json`, `--model`, `--effort` | The same, with `--json-schema` and `--sandbox` | `tests/test_engines.py` |
| The log's first line names engine, model and start time | A `forge.session` header line with engine, model, effort, role, bead, tier, round, slot and start | `tests/test_runner.py` |
| Each session in its own process group; wall-clock watchdog that counts sleep time; INT, then KILL after 60 s | The same (`[session] kill_grace`); the wait no longer costs the whole grace period when the session stops at once | `tests/test_runner.py` |
| Ctrl-C passes INT to the session's group, then KILL after 10 s; only that group is signalled | The same on SIGINT, SIGTERM and SIGHUP; a bystander process is untouched | `tests/test_runner.py` |
| A killed `sleep` must not end the loop | The loop survives any error in a pass | `tests/test_dispatcher.py` |
| `BEADS_ACTOR` is the agent's name | The same for every session; forge's own bd writes run as the bead's holder | `tests/test_runner.py`, `tests/test_tracker_contract.py` |
| bd failing means "bd is down", not "no work"; wait and retry | The same; retried with back-off; `forge run --once` exits 75 | `tests/test_dispatcher.py`, `tests/test_tracker_contract.py` |
| No beads: sleep 30 s and look again | Wake on change (a session ending, a `forge` command, bd's files) with a 2-minute poll behind it | `tests/test_dispatcher.py` |
| Local mode: the reviewer waits while the primary checkout is off `main` or has modified tracked files | The merge queue waits for the same two conditions (changes under `.beads/` and `.forge/` do not count) | `tests/test_dispatcher.py` |
| pr mode: `GH_TOKEN` from `gh auth token --user ACCOUNT`; SSH greeting must name the account; any failure stops before the first session | The same checks; the token stays in forge and no session receives it | `tests/test_remote.py` |
| One "Session cost:" note per session, three tries; the bead falls back to the one held at the start | One note and one record per real session; the bead is known because forge started the session | `tests/test_dispatcher.py` |
| Startup block: harness label, ship mode, prompt, logs, timeout, version and drift | The start line: version, project, ship mode, slots, session limit, logs, and a drift line when the project's setup is older | `tests/test_checks.py`, `tests/test_setup_update.py` |
| `TELEGRAM_*` removed from the environment before any session; notify through `direnv exec` | Sessions get an allow-listed environment (no tokens at all); `forge service` and `forge layout` start forge through `direnv exec` when the project has an `.envrc` | `tests/test_runner.py`, `tests/test_service.py` |
| A message when a session times out | One message naming the agent, the time limit and the bead | `tests/test_dispatcher.py` |
| A message at exactly the third failed session in a row | The third crash in a row parks the bead and sends one message with sound | `tests/test_dispatcher.py` |
| A message when the loop stops | "forge run stopped for <project> (exit N)" when `forge run` exits | `tests/test_checks.py` |
| Rate limits are not handled: a session every 30 s, a $0 cost note each | A limit reply is not a session; one message; wait until the parsed reset or use a fallback | `tests/test_dispatcher.py`, `tests/test_ratelimit.py` |

## Prompts and the protocol

| loop-engineering | forge | proof |
|---|---|---|
| `CODER.md` Phase 0: resume routing on the `loop` state | Done by the dispatcher; the session brief states the bead, state, round, branch and what to do | `tests/test_dispatcher.py` |
| Phase 1: claim, `feat/<desc>-<id>` branch, tests first, checkpoint commits | forge claims and creates the same branch name; the prompt keeps tests first and small commits | `tests/test_prompts.py`, `tests/test_dispatcher.py` |
| Phase 2: format, gate, `/simplify` (claude, fw) or a review pass by hand | The gate runs inside `forge handoff`; one self-review read by default; `/simplify` per tier with `simplify = true` | `tests/test_actions.py`, `tests/test_dispatcher.py` |
| Phase 3: final gate, two failures park the bead | Two gate failures promote the tier; on the hard tier they park the bead | `tests/test_actions.py` |
| Phase 3: push and open the pull request, then hand off | `forge handoff`; forge pushes and opens the pull request itself | `tests/test_remote.py` |
| The broken-main flow: gate on the base, find or file the `broken-main` bug, add the dependency, set `blocked` | `forge block`; code checks that the base really fails, files one bug and adds the dependency | `tests/test_actions.py` |
| Discovered work becomes a bug, task or child bead | `forge discovered "<title>" --type bug` | `tests/test_actions.py` |
| Review findings stay in notes, never in new beads | Findings are stored per round; only a `follow_up` ruling or `forge followup` makes a bead | `tests/test_dispatcher.py` |
| Kill only by recorded PID | In the coder prompt. forge itself signals only the process groups it started, and `forge stop --force` signals a pid only while a `forge run` holds the project's lock | `tests/test_prompts.py`, `tests/test_runner.py`, `tests/test_checks.py` |
| Never write in the primary checkout | `forge handoff` refuses there; the sandbox does not make it writable | `tests/test_actions.py`, `tests/test_engines.py` |
| `REVIEWER.md` Phase 0: resume on merge-wait, rebased, parked, escalated | Done by the dispatcher and the merge queue | `tests/test_dispatcher.py` |
| Phase 1: round number, "Review round N started" note | The round is set at handoff; the same note is written when the review starts | `tests/test_dispatcher.py` |
| Phase 1: acceptance evidence as verified, trusted or not verified | The `acceptance` list of the structured review, with the same three outcomes | `tests/test_findings.py`, `tests/test_remote.py` |
| Phase 1: the default review method (`codex exec review`, `agy-review`, `/code-review` at high effort) | Codex's full review runs `codex exec review`; `review_skill = "/code-review"` (or `agy-review`) per tier makes that the method | `tests/test_engines.py`, `tests/test_checks.py` |
| Phase 1: the gate is run last by the reviewer | The gate ran at handoff on the reviewed commit and runs again on the merged tree | `tests/test_dispatcher.py` |
| Phase 2: pass in pr mode is a comment, never an approval | forge posts the comment; approving is not on the list of allowed actions | `tests/test_remote.py` |
| Phase 2: pass in local mode: merge preconditions, `merge --no-ff`, close, `accept` | The merge queue: trial merge and gate, then the same merge, close and `accept` | `tests/test_dispatcher.py` |
| Phase 2: rebase needed on a conflict or a `CONFLICTING` pull request | `rebase` from the merge queue or from the pull request's state | `tests/test_dispatcher.py`, `tests/test_remote.py` |
| Phase 2: a failed round 1 returns the bead | The judge rules first; confirmed blockers return the bead | `tests/test_dispatcher.py` |
| Phase 2: a failed round 2 escalates to the human | A failed round promotes the tier and returns the bead; only a spec question, or the round limit, reaches the human | `tests/test_dispatcher.py` |
| Phase 2: "Review not run" parks the bead | The same note, after one retry | `tests/test_dispatcher.py` |
| The reviewer never edits code, files beads, rebases, pushes or approves | In the reviewer prompt; the allowed remote actions are checked in code | `tests/test_prompts.py`, `tests/test_remote.py` |
| Pull request text as Markdown through a quoted heredoc | Rendered by forge and passed on stdin (`--body-file -`), so nothing is expanded | `tests/test_remote.py` |
| The pull request description: bead line, summary, changes, acceptance criteria | The same sections | `tests/test_remote.py` |
| The review comment: outcome and round in the heading, counts and gate, blocking, non-blocking, evidence table | The same layout | `tests/test_remote.py` |
| `loop:<state>` and `round:<n>` labels | The same labels (plus `judge`, `planning`, `plan-review`, `planned` and `tier:<t>`) | `tests/test_states.py` |
| `bd set-state` records each change as a closed child bead of type `event` | One atomic `bd update`; the history is in `.forge/state/events.jsonl` (`forge events`, `forge show`) | `tests/test_eventscli.py`, `tests/test_showbead.py` |
| The state table in the README, checked against the prompts | The transition table in code, checked for dead ends and unknown states; prompts name no states | `tests/test_states.py` |
| A parked or escalated bead resumes when the human adds a note and reassigns it with `bd` | The same, and `forge decide` | `tests/test_dispatcher.py` |
| A "Decision from <human>" note gives an escalated bead to the reviewer | `forge decide <bead> "<text>" --review` | `tests/test_dispatcher.py` |
| The round goes back to 0 when the coder resumes an escalated bead | The round is never reset; the round limit counts from the human's last decision | `tests/test_dispatcher.py` |
| The interactive section between `LOOP INTERACTIVE` markers: orient, refine and assign, do not implement | The same section between `FORGE INTERACTIVE` markers; an old block is replaced | `tests/test_interactive.py` |
| The `SessionStart` hook runs `bd prime` | Hooks are off in forge's sessions; the brief carries what the session needs | `tests/test_engines.py` |

## Watching (`watch.py`, `queue.sh`)

| loop-engineering | forge | proof |
|---|---|---|
| Follow `current.jsonl`, one line per tool call | `forge watch` follows every running session at once | `tests/test_watch.py` |
| `--tui` | `forge watch --tui` | `tests/test_watch.py` |
| `--replay` (the newest finished log) and `--file LOG` | `forge watch --replay` and `forge watch --file LOG` (a forge log, an old loop log, or a bare engine stream; `--file` also works outside a project) | `tests/test_watch.py` |
| `--from-start` | `forge watch --from-start` | `tests/test_watch.py` |
| `--prefix` (the bead prefix) | From `[project] bead_prefix` | `tests/test_watch.py` |
| `--agent` (the agent's name) | From the log's header; old logs take it from their folder name | `tests/test_watch.py` |
| `--summary LOG` (JSON with bead, cost, turns, note) | `forge watch --summary LOG` | `tests/test_watch.py` |
| Three event formats (Claude, Codex, agy) folded into one set of totals | The engine adapters parse them once, for the runner, the watcher and the statistics | `tests/test_engines.py` |
| `classify_command`: split on `&&`, `;`, pipes; drop env assignments; paths relative to the worktree | Ported to `forge watch`, with labels for `forge` state commands | `tests/test_watch.py` |
| A totals line every 120 s | A totals line per running session every 120 s | `tests/test_watch.py` |
| Bead detection from `bd update --claim`, `[id]` in a commit, a "Review round N" note | Not needed for forge's logs (the header names the bead); kept for old logs | `tests/test_watch.py` |
| Costs from the engine or `prices.json`, always labelled "est." | The same, with the Claude 5 and Fireworks prices | `tests/test_engines.py`, `tests/test_stats.py` |
| `queue.sh AGENT`: in progress, ready next, blocked with blockers | `forge status` and `forge queue` (every role; with blockers) | `tests/test_watch.py`, `tests/test_actions.py` |
| `queue.sh --watch` | `forge status --watch` and `forge queue --watch` | `tests/test_watch.py` |

## Telegram (`notify.py`, `reply.py`)

| loop-engineering | forge | proof |
|---|---|---|
| `notify.py snapshot` and `report`: state changes found by comparing bd before and after a session | Every state change is reported from the event stream, whoever made it | `tests/test_dispatcher.py`, `tests/test_telegram_notify.py` |
| Escalated or parked: a decision message with sound and force-reply | The same, and for a plan that waits for review | `tests/test_telegram_notify.py` |
| Blocked: with sound; merge: with the pull request URL; the rest silent | Blocked with sound, merge with the URL, every other change silently; no sound at all in quiet hours | `tests/test_telegram_notify.py`, `tests/test_checks.py` |
| `notify.py send [--silent]` and `check` | `forge telegram send [--sound]` and `forge telegram check` | `tests/test_telegram_reply.py` |
| Three tries, `retry_after` up to 60 s, text cut at 4000 characters, the token never printed | The same; sends run in their own thread so the loop never waits for Telegram | `tests/test_telegram_notify.py` |
| Decision messages recorded in `sent.jsonl` (mode 0600) | The same, with the project in each row | `tests/test_telegram_notify.py` |
| `reply.py`: long poll, one reader per bot (`reply.lock`), atomic offset file, 409 back-off | The same, as a thread inside `forge run`; `forge telegram listen` runs it alone | `tests/test_telegram_reply.py` |
| A message is accepted only when chat id and sender id both equal `TELEGRAM_CHAT_ID` | Both must match; the sender id is its own setting (`TELEGRAM_USER_ID`), so a group works | `tests/test_telegram_reply.py` |
| A reply becomes a "Decision from <human> (Telegram)" note and an assignment; a name prefix picks the agent | The same through `forge decide`; the decision also becomes a precedent | `tests/test_telegram_reply.py` |

## Switching models (`swap.py`)

| loop-engineering | forge | proof |
|---|---|---|
| `swap.py status`: configured roles, efforts, busy or idle, provider quotas | `forge route`: the route in effect for every role and tier, where it comes from, and usage | `tests/test_routes.py` |
| `swap.py menu`: seven numbered pairings | `forge route menu [<n>]`: the same seven | `tests/test_routes.py` |
| `swap.py set`: shortcuts (`opus`, `sonnet`, `codex`, `agy`, with `-high`/`-med`/`-low`) or `engine:model@effort` | `forge route set <role>[.<tier>] <spec>` with the same shortcuts (and `gemini`, `local`, `haiku`, `fable`); `forge route clear` | `tests/test_routes.py` |
| `swap.py stop [-f]` | `forge stop` (finish what runs, then exit) and `forge stop --force` | `tests/test_checks.py` |
| `swap.py set <coder> <reviewer>`, `set --coder SPEC`, `set --reviewer SPEC` | One role per command: `forge route set coder <spec>`, `forge route set reviewer <spec>`; both at once with `forge route menu <n>` | `tests/test_routes.py` |
| `swap.py set --dry-run` and `swap.py menu --dry-run` | `forge route set <role> <spec> --dry-run` and `forge route menu <n> --dry-run` show the change and write nothing | `tests/test_routes.py` |
| `swap.py --file PATH` (another `loop.toml`) | `--project DIR` on every command | `tests/test_cli.py` |
| `swap.py auto`: swap when a provider is limited, at 85 % of 5 hours or 95 % of the week | Built into `forge run`: every job is routed when it starts, around a limited or nearly full provider when a fallback is listed | `tests/test_routing.py`, `tests/test_dispatcher.py` |
| `swap.py auto --once` (evaluate once) | `forge route` prints the route every role and tier would get now, and why when it is not the configured one | `tests/test_routes.py` |
| `swap.py auto --dry-run` (print the planned swap) | `forge run --dry-run` lists each job with the route it would get and, for a detour, the reason; nothing starts | `tests/test_checks.py` |
| `swap.py auto --interval SECONDS` | Not a setting: usage is read again for every job, and `[dispatch] poll` is the slowest the loop ever looks | `tests/test_usage.py`, `tests/test_config.py` |
| `swap.py auto --threshold` and `--weekly-threshold` | `[rate_limits] five_hour_threshold` and `[rate_limits] weekly_threshold` (0.85 and 0.95) | `tests/test_usage.py`, `tests/test_routing.py` |
| `swap.py auto --engines`, `--coder-order`, `--reviewer-order` | `[rate_limits.fallback] coder` and `[rate_limits.fallback] reviewer`: the routes to try, in order, per role; a provider that is not listed is never swapped to | `tests/test_routing.py` |
| Usage sources: Claude rate-limit events and the herdr cache, Codex session `rate_limits`, `agy -p /usage` | The same, plus what forge's own sessions report | `tests/test_usage.py` |
| Never interrupt a busy loop; "busy" guessed from process names | A change applies from the next job; forge knows its own sessions | `tests/test_routes.py`, `tests/test_dispatcher.py` |
| The swap is written to `loop.toml` and read before the next session | An override is written to `.forge/state/routes.json` and read for every job | `tests/test_routes.py` |
| Auto-swap also moves a role when coder and reviewer share one provider | **Not kept.** Each tier's routes are chosen on purpose in `forge.toml` (the hard tier already reviews on a second model family). See QUESTIONS.md, question 3 | `docs/QUESTIONS.md` |
| Loops are found and started through Herdr (`hc ls`, `hc run --bg`) | There is one process to start: `forge layout` (Herdr panes), `forge service install` (launchd) or `forge run` | `tests/test_setup_layout.py`, `tests/test_service.py` |

## Configuration (`config.py`, `project.md`)

| loop-engineering | forge | proof |
|---|---|---|
| `loop.toml`: project, ship, coder and reviewer tables | `forge.toml`: the one file, with routing by tier, budgets and the rest | `tests/test_config.py` |
| Every error printed with its key path | The same, with "did you mean" for unknown keys | `tests/test_config.py` |
| `config.py check` | `forge config check` | `tests/test_cli.py` |
| `config.py get KEY` | `forge config get <section.key>` | `tests/test_checks.py` |
| `config.py export` (KEY=value lines) | `forge config export` (the old names) | `tests/test_checks.py` |
| `config.py roles` | `forge config roles` | `tests/test_checks.py` |
| `project.md` `KEY=` lines read by run.sh and the Telegram scripts | Nothing reads them; `forge migrate` turns them into `forge.toml` | `tests/test_setup_migrate.py` |
| The project overlay's facts: paths, stack, gate, services, extra review checks | `[project] facts` and `[project] gate`, at the end of every prompt | `tests/test_config.py` |
| The list of remote actions per role in `project.md` | A table in `remote.py`, checked in code before every remote command | `tests/test_remote.py` |

## Setup (`bootstrap.sh`, `lib.sh`, `update.sh`, `worktrees.sh`, `layout.sh`)

| loop-engineering | forge | proof |
|---|---|---|
| `bootstrap.sh`: validate prefix, names, engines, ship mode; check the tools | `forge init`: every check before any change | `tests/test_setup_init.py` |
| `git init -b main`, `uv init`, ruff and pytest, the `I` rule, a smoke test | The same steps, each skipped when already done | `tests/test_setup_init.py` |
| `bd init --prefix`, `bd setup claude/codex` | `forge init` runs both (a failing `bd setup` is tolerated) | `tests/test_setup_init.py` |
| The harness files copied into `.loop/` from the `harness-files` list | Nothing is copied: forge is an installed tool (`uv tool install --editable ~/forge`); sessions reach it through a shim that runs the same installation | `tests/test_dispatcher.py`, `tests/test_setup_doctor.py` |
| `HARNESS_VERSION` stamp and "harness is N commits behind" | `.forge/version.json` and `forge update --check` (drift), shown at start | `tests/test_setup_update.py` |
| `install_interactive`: after the first H1 outside a code fence, before the beads block | The same placement | `tests/test_interactive.py` |
| `update.sh`: every check before any change; no running loops; markers intact; no local edits unless `--force`; commits nothing | `forge update`: the same rules | `tests/test_setup_update.py` |
| `update.sh` migrates `ralph/` to `.loop/` | `forge migrate` (from `.loop/` to forge; a dry run unless `--apply`; `.loop/` is left in place) | `tests/test_setup_migrate.py` |
| `worktrees.sh`: first commit, the coder worktree, the reviewer worktree, `uv sync` in each | `forge init` and `forge update`: N coder worktrees, a reviewer and a merge worktree, the setup command in each; `forge migrate` reuses the old two | `tests/test_setup_init.py`, `tests/test_setup_migrate.py` |
| `layout.sh` (broken: the removed `herdr` CLI): loops, queues, watchers and a Beads pane | `forge layout` on `herdr-app`: run, watch and queue panes; safe to run again | `tests/test_setup_layout.py` |
| `layout.sh` and `run.sh` disagree on defaults, and `LOOP_EFFORT` is not passed | One set of defaults in `config.py`; the layout only starts `forge` commands | `tests/test_setup_layout.py` |
| The dev-env-setup skill | The forge-init, forge-refine and forge-status skills; `forge skill install` | `tests/test_skills.py` |
| `restore.py` / `/restore-spaces` rebuilds the loop's panes after a restart | `forge layout` (again) and `forge service install` | `tests/test_setup_layout.py`, `tests/test_service.py` |

## The local model (`ralph`, `ralph-auto`)

| loop-engineering | forge | proof |
|---|---|---|
| `ralph local`: Claude Code on the PC's Ollama through a tunnel; all the `ANTHROPIC_*` variables; a 64k context; a 3 h limit | The `claude-local` engine with the same recipe (`[local]`) | `tests/test_engines.py`, `tests/test_dispatcher.py` |
| The tunnel is started and checked before the loop | The endpoint and the model are checked before every dispatch; `[local] connect_command` starts the tunnel | `tests/test_routing.py` |
| `ralph check` | `forge doctor` (tools, tunnel, model) | `tests/test_setup_doctor.py` |
| `ralph opus` / `ralph sonnet` | `forge route set coder opus` / `sonnet` | `tests/test_routes.py` |
| `ralph-auto`: `model:opus`, `model:local`, `model:local-fast` labels pick the model per bead | `tier:hard`, `tier:trivial` labels and the routing table | `tests/test_dispatcher.py` |
| `ralph-auto`: a local bead moves to Sonnet at review round 2 | A failed round promotes the tier, so the next session runs on the next model up | `tests/test_dispatcher.py` |
| `ralph-auto` restarts the loop to change the model, waiting for a session to end | Each job is routed on its own; nothing is restarted | `tests/test_dispatcher.py` |
| If the PC is off, local beads wait; it never falls back to Claude | `[local] fallback = "wait"` does that. **The default is different** (`"cloud"`): see QUESTIONS.md, question 2 | `tests/test_routing.py` |
| A reviewer's finding goes back to the coder on the reviewer's word | `[review] require_repro = "off"` does that (with the judge in between). **The default is different**: a finding blocks only when a test forge ran proves it; see QUESTIONS.md, question 13 | `tests/test_repro.py` |
| A Claude session has every Claude Code tool (subagents, web search, skills) | `[engines.claude] lean = false` does that, or add tools per role under `[tools]`. **The default is different** (only the tools a role needs): see QUESTIONS.md, question 12 | `tests/test_engines.py` |
| A Claude session sees every MCP server and claude.ai connector of your account (Google Drive and the like) | `[sandbox] mcp = true` does that. **The default is different** (off): see QUESTIONS.md, question 10 | `tests/test_engines.py` |
| `~/.ralph-local-enabled` must exist before the local model is used | **Not kept.** The routing table says which tier uses the local model; change `[routing.trivial.coder]` to opt out. See QUESTIONS.md, question 2 | `docs/QUESTIONS.md` |
| `qwen3-coder:30b` as the fast local model (`ralph local fast`) | `[local] model`, or `forge route set coder.trivial claude-local:qwen3-coder:30b` | `tests/test_routes.py` |

## The old tests

Each test file of `loop/tests`, and the forge tests that protect the same behaviour.

| loop-engineering | forge | proof |
|---|---|---|
| `_layout_helpers.py` (a fake `herdr`) | A fake `herdr-app` | `tests/test_setup_layout.py` |
| `test_acceptance_evidence.py` | The acceptance list of the structured review and the evidence table | `tests/test_findings.py`, `tests/test_remote.py` |
| `test_bead_scope.py` | The coder prompt ("only what the bead asks"), scope creep as a P0, `forge discovered` | `tests/test_prompts.py`, `tests/test_actions.py` |
| `test_bootstrap_dot_loop.py` | `forge init` writes `forge.toml` and `.forge/` | `tests/test_setup_init.py` |
| `test_bootstrap_engines.py` | Engines are routes; `forge doctor` requires the tools the routes use | `tests/test_setup_doctor.py`, `tests/test_config.py` |
| `test_bootstrap_interactive.py` | The interactive section's placement | `tests/test_interactive.py` |
| `test_bootstrap_prefix.py` | The prefix rule in init and config | `tests/test_setup_init.py`, `tests/test_config.py` |
| `test_config.py` | The config schema and its errors | `tests/test_config.py` |
| `test_harness_drift.py` | Drift between the project's setup and this forge | `tests/test_setup_update.py` |
| `test_layout_beads_pane.py` | The queue pane (`forge queue --watch`) | `tests/test_setup_layout.py` |
| `test_layout_engines.py` | The layout starts `forge` commands only; engines come from the routes | `tests/test_setup_layout.py` |
| `test_layout_panes.py` | The run, watch and queue panes; nothing duplicated on a second run | `tests/test_setup_layout.py` |
| `test_layout_queue_panes.py` | The queue pane | `tests/test_setup_layout.py` |
| `test_layout_watchers.py` | The watch pane | `tests/test_setup_layout.py` |
| `test_notify.py` | The notifier | `tests/test_telegram_notify.py` |
| `test_pr_markdown.py` | The pull request body and the review comment | `tests/test_remote.py` |
| `test_queue.py` | The queue view | `tests/test_watch.py` |
| `test_queue_docs.py` | The commands the skills and prompts name exist | `tests/test_skills.py`, `tests/test_prompts.py` |
| `test_remote_allow_list.py` | The allowed remote actions per role | `tests/test_remote.py` |
| `test_reply.py` | The reply reader | `tests/test_telegram_reply.py` |
| `test_reply_docs.py` | The decision message tells how to answer; the interactive section names real commands | `tests/test_telegram_notify.py`, `tests/test_interactive.py` |
| `test_review_method.py` | Codex's review command, and a review method per tier | `tests/test_engines.py`, `tests/test_checks.py` |
| `test_routing_state.py` | The state table | `tests/test_states.py` |
| `test_run_agy.py` | The agy command line and stream | `tests/test_engines.py` |
| `test_run_busy_primary.py` | The merge queue waits for a busy primary checkout | `tests/test_dispatcher.py` |
| `test_run_disallowed_tools.py` | `ScheduleWakeup` and `CronCreate` are disallowed | `tests/test_engines.py` |
| `test_run_fw.py` | The fw launcher, its model and its check | `tests/test_dispatcher.py`, `tests/test_config.py` |
| `test_run_github_account.py` | The pinned account and the SSH greeting | `tests/test_remote.py` |
| `test_run_notify.py` | Messages for a timeout, repeated failures and state changes | `tests/test_dispatcher.py` |
| `test_run_pause.py` | The loop survives errors; `forge pause`, `forge resume`, `forge drain` | `tests/test_dispatcher.py`, `tests/test_control.py` |
| `test_run_prefix.py` | The bead prefix in config and in old-log bead detection | `tests/test_config.py`, `tests/test_watch.py` |
| `test_run_startup_block.py` | The start line | `tests/test_checks.py` |
| `test_run_watchdog.py` | The wall-clock watchdog and the group kill | `tests/test_runner.py` |
| `test_swap.py` | Specs, presets, overrides, usage and automatic detours | `tests/test_routes.py`, `tests/test_routing.py`, `tests/test_usage.py` |
| `test_update.py` | `forge update` | `tests/test_setup_update.py` |
| `test_watch.py` | The watcher | `tests/test_watch.py` |
| `test_watch_tui.py` | The full-screen view | `tests/test_watch.py` |

## Known gaps of loop-engineering that forge closes

| loop-engineering | forge | proof |
|---|---|---|
| `layout.sh` calls the removed `herdr` CLI | `forge layout` uses `herdr-app` | `tests/test_setup_layout.py` |
| `run.sh` does not detect rate limits | Handled for every engine | `tests/test_ratelimit.py` |
| `harness_paths` and `drift_line` are duplicated; overlay readers written three ways | One package, one reader | `tests/test_config.py` |
| `loop.toml` was not wired into `run.sh` and the Telegram scripts (at `eaa45d2`) | `forge.toml` is the only source | `tests/test_config.py` |
| The repo's own install is stamped with another machine's path, so drift detection does nothing | The stamp holds the forge version and a hash, no path | `tests/test_setup_update.py` |
| `swap.py` decides "busy" from process names | forge knows its own sessions | `tests/test_dispatcher.py` |
| Claude usage depends on a cache file another tool writes | forge also records what its own sessions report | `tests/test_usage.py` |
| The Telegram check assumes a private chat | Chat and sender are separate | `tests/test_telegram_reply.py` |
| No local-model support in the harness | The `claude-local` engine | `tests/test_engines.py` |
