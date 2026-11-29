# What loop-engineering does today

Read-only inventory of `RBastian32/loop-engineering`, branch `feat/multi-engine-model-swap` (commit `eaa45d2`). Line numbers are approximate. Read the code itself for details.

## loop/run.sh: the agent loop
- **Usage:** `run.sh AGENT PROMPT_FILE`. The prompt is re-read every iteration, with `project.md` appended (`LOOP_OVERLAY`, `LOOP_PRINT_PROMPT=1`).
- **Settings:** `LOOP_ENGINE` (claude|codex|fw|agy), `LOOP_MODEL`, `LOOP_EFFORT` (low|medium|high), `LOOP_SESSION_TIMEOUT` (default 2h), `LOOP_STREAM_LOG`, `LOOP_LOG_DIR`, `LOOP_SHOW_BEAD`, `LOOP_KEEP_AWAKE` (`caffeinate -i`).
- **Engine command lines:**
  - claude: `claude -p PROMPT --model M [--effort E] --dangerously-skip-permissions --disallowedTools ScheduleWakeup CronCreate [--verbose --output-format stream-json]`. A scheduled wakeup keeps `-p` alive after its result.
  - fw: `fw --model M -- -p ...`. A model is required, and `fw --check` runs at startup.
  - codex: `codex exec --json --dangerously-bypass-approvals-and-sandbox [-m M] [-c model_reasoning_effort=E] PROMPT`.
  - agy: `agy -p PROMPT --dangerously-skip-permissions [--model] [--effort] [--output-format stream-json]`.
- **Session log:** the first line is `{"type":"loop.session",engine,model,started}`, written with jq; then the session is appended with `tee -a`. A `current.jsonl` symlink points at the newest log.
- **Sessions:** each runs in its own process group (`set -m`). A wall-clock watchdog stops it: INT, then KILL after 60 s. GNU timeout counted only awake time and let a session run 12h52m (lpe-k08). Ctrl-C passes INT to the group, then KILL after 10 s. A killed `sleep` must not end the loop (lpe-qi4).
- **bd:** `BEADS_ACTOR` is set to the agent name, so that `--claim` works. `bead_count` returns -1 when bd fails, because the embedded Dolt database allows one writer at a time, and the loop then waits 30 s. "No beads" means a 30 s sleep.
- **Local mode:** the reviewer waits while the primary checkout is not on `main` or has modified tracked files outside `.beads/`.
- **pr mode:** `GH_TOKEN` comes from `gh auth token --user GITHUB_ACCOUNT`. For an SSH origin, `ssh -T` must greet the same account. Any failure stops the loop before the first session.
- **Cost:** `record_cost` runs `watch.py --summary` after the session and writes one "Session cost:" note, with 3 retries. When the log names no bead, it falls back to the one bead held at the start.
- **Startup block:** harness label, ship mode, prompt files, logs, timeout, version and drift ("harness is N commits behind").
- **Telegram:** `TELEGRAM_*` is removed from the environment before any session starts. notify runs through `direnv exec PRIMARY`. Messages are sent for a session timeout, for exactly the 3rd failed session in a row, and from the EXIT trap ("loop stopped").
- **Not handled:** rate-limit results are never detected (see sandbox-metrics.md).

## Prompts
- `CODER.md` (291 lines):
  - **Phase 0:** resume routing on `loop` state: `returned`, `rebase`, `parked`/`escalated`, then git checks.
  - **Phase 1:** claim, `feat/<desc>-<id>` branch, tests first, checkpoint commits.
  - **Phase 2:** format, gate, `/simplify` (claude/fw) or a review pass by hand (codex/agy).
  - **Phase 3:** verify work, final gate (fail twice means park), push and PR (pr mode), hand off.
  - Also: the broken-main flow (detach to BASE, run the gate, find or create a `broken-main` bug bead, add a dependency, set state blocked); discovered work becomes bug, task or child beads; review findings stay in notes, never in new beads; kill only by recorded PID.
- `REVIEWER.md` (358 lines):
  - **Phase 0:** resume on merge-wait, rebased, parked, escalated.
  - **Phase 1:** round number, read spec and notes and PR, read the diff, check the spec and trap list, acceptance evidence (verified, trusted or not verified), run the default method (`codex exec review`, `agy-review`, or `/code-review` at high effort), run the gate last.
  - **Phase 2:** pass (pr mode comment; local mode merge preconditions, `merge --no-ff`, close, accept), rebase needed, fail in round 1 (returned), fail in round 2+ (escalated), review not run (parked).
  - **Rules:** never edits code, files beads, rebases or pushes, and never approves a PR. Comments are PR Markdown in a quoted heredoc.
- **Routing state:** `loop:<value>` and `round:<n>` labels set with `bd set-state`. bd records each change as a closed child bead of type `event`. The value table is in loop/README.md, and `tests/test_routing_state.py` checks that the prompts agree with it.
- **Interactive section** (`interactive.template.md`), between `<!-- BEGIN/END LOOP INTERACTIVE -->` markers in CLAUDE.md and AGENTS.md: orient the person, refine and assign, don't implement; run gh as GITHUB_ACCOUNT; close and done steps after a merge.

## loop/watch.py (1,635 lines)
- **Modes:** follows `current.jsonl` (re-resolving the symlink every poll), `--tui` (Rich Live; replaced a scroll-region version that crashed on resize), `--replay`, `--file`, `--from-start`, `--prefix`, `--agent`, `--summary LOG`.
- **Formats:** Claude stream-json, `codex exec --json` and agy events, all folded into one set of session totals.
- **Display:** one line per tool call, with `classify_command` splitting `&&`/`;`/`|` segments and removing env assignments. Paths are shown relative to the worktree, `/simplify` counts as a review step, and a totals line prints every 120 s.
- **Bead detection:** only three commands count: `bd update <id> --claim`, `[<id>]` in a `git commit`, and a `bd note <id> "Review round N started|restarted|resumed"`. The id pattern is prefix + 3–8 character hash + `.N`.
- **Cost:** reported costs replace earlier ones per log. codex, agy and fw are unpriced; fw is estimated from `prices.json` (input, cached, cache write, output). Everything is labelled "est.".
- **`--summary` JSON:** bead, agent, engine, model, label, cost, elapsed, turns, output, thinking, context, cached, closed, note.

## loop/notify.py and loop/reply.py (Telegram)
- **notify commands:**
  - `snapshot FILE`; `report FILE --agent N` sends the state changes:
    - escalated or parked: a decision message with sound and `force_reply`, asking for a reply that starts with an agent name;
    - blocked: with sound;
    - merge: with the PR URL;
    - others silent.
  - Also `send [--silent]` and `check`.
- **notify behavior:** 3 tries, honouring `retry_after` up to 60 s; text cut at 4000 characters; exit 0 except for `check`; tokens are never printed. Decision messages are appended to `~/.local/state/loop-telegram/sent.jsonl` (mode 0600).
- **reply:**
  - Long-polls `getUpdates` (timeout 30 s), with `reply.lock` allowing one reader per bot and an atomic `state/offset` file. A 409 means exponential back-off up to 60 s.
  - **Security:** a message is accepted only when both chat id and sender id equal `TELEGRAM_CHAT_ID`, so it assumes a private chat.
  - `decide` checks that the bead is in a decision state and assigned to the human. It writes the note `Decision from <HUMAN> (Telegram): ...`, then `bd update --if-assignee=<human> --assignee=<agent>`. A name prefix picks the agent; otherwise "Review not run" goes to the reviewer and the rest to the coder.

## loop/swap.py (newest)
- **Commands:** `status`, `menu` (7 presets), `set`, `stop [-f]`, `auto [--once] [--dry-run]`. Specs are shortcuts (opus, sonnet, codex, gemini, flash with -high/-med/-low) or `engine:model@effort`.
- **Herdr:** loops are found with `hc ls`/`hc get` and started with `hc run --bg --no-parent --outlive-parent`. A loop counts as busy if a claude/codex/agy/fw child process exists.
- **Usage sources:**
  - Claude: `~/.cache/herdr-usage/claude.json` (five_hour, seven_day), plus `rate_limit_event` in the logs.
  - Codex: `rate_limits` in `~/.codex/sessions/**/*.jsonl`.
  - agy: `agy -p /usage`.
- **Auto swap:** happens when a provider is rate-limited, at ≥85% of the 5-hour window, or at ≥95% of the weekly window, or when both roles use one provider. It never interrupts a busy loop. Order: coder codex, sonnet, gemini; reviewer gemini, sonnet, codex.

## loop/config.py (loop.toml)
- **Schema:** `[project] primary, bead_prefix, human`; `[ship] mode, github_account`; `[coder]/[reviewer] name, engine, model, worktree`.
- **Validation:** every error printed with its key path. Commands: `check`, `get`, `export`, `roles`.
- **Not wired in:** run.sh, notify.py and reply.py still read `project.md` `KEY=` lines.

## skills/dev-env-setup/scripts
- **bootstrap.sh:**
  - Validates the prefix, names, engines and ship mode, and checks for git, uv, bd, jq and claude (plus gh and the engine CLIs when used).
  - Runs `git init -b main` and `uv init`, adds ruff and pytest, excludes `.loop` from ruff, adds the `I` rule and writes a smoke test.
  - Runs `bd init --prefix`, `bd setup claude/codex` and the interactive section install.
  - Copies the `harness-files` list, writes the `HARNESS_VERSION` stamp and renders `project.md`, then runs the gate.
- **lib.sh:** `install_interactive` (after the first H1 outside a code fence, before the beads block), `write_stamp`, `harness_paths`, `drift_line` (counts only commits that touch installed files).
- **update.sh:** every check runs before any change (no running loops, no old prompt files, a clean clone, `project.md` keys complete, markers intact, no local edits unless `--force`). It migrates `ralph/` to `.loop/`, copies, re-stamps, shows the diff and commits nothing.
- **worktrees.sh:** first commit (pushes main in pr mode), the coder worktree on branch `loop`, the reviewer worktree detached at main, then `uv sync` in each.
- **layout.sh:** broken, because it uses the removed `herdr` CLI. The current CLI is `herdr-app do space.new / tab.new / pane.split '{"pane":..,"direction":..,"argv":[...]}'`, `pane.swap`, `pane.rename`. Layout: queues on top and loops below in one tab; watchers and a Beads list in the calling tab.
- **queue.sh `[--watch] AGENT`:** in progress, ready next, and blocked with their blockers.

## Tests (loop/tests, 37 files, run with `uv run pytest`)
- **How they work:** fake bd, claude, codex, agy, fw, uv, gh, ssh, sleep, date and herdr scripts on PATH; a temporary HOME; a fake Telegram server (`TELEGRAM_API_URL`); scratch git clones.
- **What they protect:** acceptance evidence, bead scope, bootstrap (install into `.loop`, engines, interactive section, prefix), config (39 tests), harness drift, layout (beads pane, engines, panes, queue panes, watchers), notify (59 tests), PR Markdown, queue, remote allow list, reply (39 tests), review method, routing state, run.sh (agy, busy primary, disallowed tools, fw, GitHub account, notify, pause, prefix, startup block, watchdog), swap (11 tests), update (25 tests), watch (96 tests), watch TUI.

## Known bugs and gaps
1. layout.sh calls the removed `herdr` CLI.
2. run.sh doesn't detect rate limits.
3. `harness_paths` and `drift_line` are duplicated in run.sh and lib.sh; overlay readers are written three ways.
4. The config.py docstring says the Telegram scripts use `load()`; they don't.
5. The repo's own `.loop/` install is behind and stamped with another machine's path, so drift detection does nothing.
6. layout.sh doesn't pass `LOOP_EFFORT`, and the default reviewer model differs between layout.sh (sonnet) and run.sh (opus).
7. A test docstring is out of date about reviewer engines.
8. swap.py decides "busy" from process names.
9. Claude usage depends on a cache file that another tool writes.
10. The Telegram security check works only in a private chat.
11. loop-engineering has no local-model support. The Mac uses `~/.local/bin/ralph` and `ralph-auto` (copies in `local-engine/`) to run Ralph on Qwen through an SSH tunnel.
