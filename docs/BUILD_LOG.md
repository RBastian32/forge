# Build log

One short entry per milestone: what was built, the test count, what is left. The newest entry is at the bottom. If the build stops part-way, the last entry says where to pick up.

## Before milestone 1 (2026-11-29)

- Read the brief, everything in `docs/evidence/`, and loop-engineering (`run.sh` in full, the README's routing-state table, the feature inventory for the rest).
- Probed the real tools on the Mac without calling a model: `bd` 1.3.4 (atomic `bd update`, JSON shapes, worktree sharing, which files change on a write), Claude Code 2.1.332 flags (`--max-turns` exists though it is not in `--help`), Codex 0.172.0, agy 1.5.20, `herdr-app`.
- Wrote `docs/ARCHITECTURE.md` and `docs/DECISIONS.md`.
- Next: milestone 1 (config, bd wrapper, state machine, the `forge` state subcommands).

## Milestone 1: config, bd wrapper, state machine, state commands (2026-11-29)

Built:
- `forge.toml` loading and validation (`config.py`): every problem reported with its key path, unknown keys rejected with a "did you mean", the brief's routing defaults, the project facts for prompts.
- The bd driver (`beads.py`): one atomic `bd update` per transition, retries on the single-writer lock, "bd is down" kept apart from "no work".
- The state machine as one table (`states.py`), with the `loop:` / `round:` / `tier:` labels.
- The state commands (`actions.py`, `cli.py`): `forge handoff` (runs the gate; first failure lets the same session fix it, second promotes the tier), `park`, `block` (code checks that the base really fails before filing the broken-main bug), `note`, `discovered`, `decide`, `done`, `tier`, `status`, `config`. Every command has `--json`.
- The event stream, per-bead state files and the wake file (`records.py`); the scrubbed environment (`env.py`); git and gate helpers.
- Test doubles: an in-memory tracker and a fake `bd` binary, with a contract test that runs the same checks against the real `bd` 1.3.4.

Tests: 89 passing (`scripts/check.sh`: ruff format, ruff check, mypy strict, pytest). 8 of them run the real `bd`.

Changed from the first design: the review round is never reset (the old loop reset it to 0 after a decision). `review.max_rounds` counts rounds since the human's last decision instead.

Left: everything from milestone 2 on.

### Milestone 1 review (fresh-context verifier) and fixes

A separate reviewer session read milestone 1 and ran its own probes. Confirmed and fixed, each with a regression test:
- The real `bd` refused every handover of an in-progress bead (see `docs/notes/bd-holder-reassign.md`). Transitions are now guarded and run as the holder.
- `bd` refusals (bad id, invalid value) were retried for 12 s and reported as "busy". They now fail at once; only lock-type failures are retried.
- A session could run the human's commands (`decide`, `done`, `tier`, `--as`). They are refused inside a session.
- `handoff` accepted another bead's branch, and accepted a returned bead with no new commit (burning a review round).
- `forge block` on the broken-main bug itself deadlocked it.
- Setting one key of a `[routing...]` table wiped the other defaults in that table.
- `decide`: "acceptance criteria are wrong" was read as "accept"; accepting a bead with no work was allowed; a refused `--review` left a stray note.
- Config values that would break later (a worktree equal to the primary checkout, zero poll time, and others) are rejected; the session environment blocks more secret-looking names and passes proxy and certificate variables.

Tests after the fixes: 108 passing, 10 of them on the real `bd`.

### Queued: milestone 8 (received 2026-11-29 from the planning session)

After milestones 1-7: `forge route` (manual model overrides and presets, 8a), `forge service` and a re-runnable `forge layout` (8b), Claude Code skills plus `forge skill install` (8c), then `docs/ROADMAP.md`. The full text is in `docs/BRIEF.md` under "How to work", item 8. Routing (milestone 4) is being built with an override layer so that 8a only adds commands.

### Queued: milestone 9 and the parity check (received 2026-11-29 from the planning session)

After milestone 8: thirteen research features (lessons file, tests-first proof, mutation testing for hard beads, spec check before assigning, flaky-test handling, gate on main after each merge, context packs, shared budgets, dry run with cost forecast, `forge inbox`, `forge show`, pause/drain/quiet hours, secret scan), then `docs/PARITY.md` with a test, which also means: the `fw` engine comes back as a profile, `/simplify` stays as a per-tier option (default off), every `LOOP_*` switch gets an equivalent, and `forge status` covers `queue.sh` including `--watch`. The full text is in `docs/BRIEF.md`, items 9 and 10. This replaces the "proposed, not decided" roadmap line of milestone 8.

## Milestone 2: engines, fake engines, dispatcher, watchdog, rate limits, cost records (2026-11-29)

Built:
- Engine adapters behind one interface (`engines/`): Claude Code, Claude Code on the local model (the `ai-study` environment recipe), Codex (`codex exec --json`, and `codex exec review` for a full review) and agy. Each builds the command line, parses its stream into common events, reads structured output and reports or estimates cost. The three stream parsers are built from real session logs on the Mac.
- Per-session confinement (`sandbox.py`): a generated Claude Code settings file (sandbox on, no unsandboxed commands, writes limited to the worktree plus the shared `.git`, `.beads`, `.forge/state` and the uv cache, deny rules for keys and configuration, hooks off) and an allow-listed environment.
- The session runner (`runner.py`): own process group, wall-clock watchdog, INT then KILL, leftover children of the session killed with its group, JSONL log with a header line.
- Rate limits (`ratelimit.py`): a limit reply is recognised on all three engines, its reset time parsed, and it is not counted as a session. One message per limit; the dispatcher waits or uses a configured fallback.
- The dispatcher (`dispatcher.py`, `forge run`): jobs from bead states, coder slots with their own worktrees, work in flight before new work, one cost record and one "Session cost:" note per real session, tier promotion after two sessions without a handoff, parking after three crashes, `run.json`, the event stream, wake on change.
- Fake `claude`, `codex` and `agy` binaries that play a scripted session (and really run the `forge` commands in it), plus stream fixtures including the rate-limit session from the evidence.

Tests: 229 passing in about 45 s (run in parallel).

Not verified here (needs a real session; it is in the smoke test of milestone 7): that Claude Code accepts every key in the generated settings file, that `uv run` works inside its sandbox with the listed writable directories, and the exact rate-limit wording of Codex and agy (their fixtures are written from the documented shapes, not captured).

## Milestone 3: prompts, session brief, structured findings, round-2 rule, judge, precedents (2026-11-29)

Built (developed together with the dispatcher, because it needs prompts to run anything):
- Role prompts for coder, reviewer, judge and classifier: 3.0, 3.6, 2.4 and 0.9 KB (the old CODER.md and REVIEWER.md were 24.5 and 28.3 KB). A test keeps each under 6 KB and checks that every `forge` command a prompt names exists.
- The session brief (`brief.py`): bead, spec, state, round, tier, branch, worktree, base, gate, the confirmed findings to fix, the latest decision, and what happened in the previous session.
- Structured findings (`findings.py`): the schema, the severity policy (only P0 with evidence and a spec line can block), and the round-2 rule in code (a later round may block only on an unfixed earlier finding or on lines the fix changed).
- The judge flow (`review.py`): runs only when something would block; rulings `blocks`, `not_blocking`, `follow_up`, `spec_question`; follow-ups become unassigned beads; only a spec question reaches the human; a failed round promotes the tier; `forge dispute`, `forge findings list`, `forge followup`.
- Precedents (`precedents.py`, `forge precedents`): seeded with ten rules from the evidence; each decision on an escalated bead adds one.

Left for later milestones: tier classification, local-model health in the live loop and usage-based swapping (4); planning, the merge queue and pull requests (5); Telegram, watch, stats, eval and the setup commands (6).

## Milestone 4: tiers, routing, promotion, the local engine (2026-11-29)

Built:
- Tier classification: a bead with no `tier:` label gets one cheap classifier session (Haiku by default) before any coding; the suggestion is written as a label and a note, and a classifier that gives no answer costs one session and the bead gets `standard`.
- The router (`routing.py`): `forge.toml` table, then a manual override file (the commands for it come in milestone 8), then detours that are always said out loud: the local model's PC is down (cloud route, or wait if `local.fallback = "wait"`), a provider is at its limit (fallback or wait), or a provider is nearly full (fallback).
- The local engine in the live loop: endpoint and model check before dispatch (cached for a minute), an optional `connect_command` for the tunnel, its own 3-hour session limit, no dollar budget, cost recorded as local.
- Usage sources ported from `swap.py` (`usage.py`): forge's own sessions, the herdr cache, Codex session files, `agy -p /usage`.
- Promotion: two gate failures, two sessions without a handoff, or a failed review round move a bead up one tier; a test shows a trivial bead leaving the local model after one failed round.
- The `fw` engine (Claude Code on Fireworks, with `fw --check`) and `/simplify` as a per-tier option, both kept from loop-engineering (decisions D37, D38).

Tests: 248 passing.

### Milestones 2-3 review (fresh-context verifier) and fixes

A second reviewer session probed milestones 2 and 3 and confirmed nine bugs. All are fixed, each with a regression test:
- A limit reply from the local model was never waited on (the router skipped the limit check for that route), so a session started on every pass: the old loop's worst bug again, in one corner. Limits now apply to every route.
- An error while building a session (for example a full disk when writing the settings file) stopped `forge run`. The loop now survives any error in a pass, counts failed starts against the bead and parks it after three. A damaged `limits.json` is ignored instead of crashing.
- Follow-up beads could be filed twice if filing failed halfway; they are now saved one by one.
- After a park at the round limit and a plain reassign, the coder's brief did not show the confirmed findings.
- A later-round finding could borrow an earlier finding's id to count as "unfixed" from any file; it must now be in the same file.
- A `follow_up` ruling vanished from the merge-time list when automatic follow-up beads were turned off.
- Uncommitted work in a detached worktree was thrown away when the slot was reused; it now goes to a `forge/rescued-…` branch, and a half-done rebase is aborted and logged.
- Every timeout waited the full grace period (60 s by default) even when the session stopped at once.
- `forge run --once` exited 0 when bd could not be read; it now exits 75.
- Also from its notes: stored findings or rulings are acted on without paying for another session; `decide --review` sets the old findings aside so the review really runs again; time zones such as "(UTC)" are parsed; hitting forge's own turn or budget cap is no longer mistaken for a provider limit.

Reported but left as they are: escalations and round-limit parks do not call the notifier directly (milestone 6 reports every state change from the event stream); the Claude sandbox settings keys and `codex exec review --base … "<prompt>"` could not be checked without a real session (they are in the smoke test).

### Milestone 5, part 1: the merge queue (2026-11-29)

- `mergequeue.py`: one merge at a time; trial merge plus gate in the merge worktree; the base then moves to exactly the tested commit (fast-forward in the primary checkout after the old preconditions, or a ref update for an epic branch). A conflict, or a gate that fails only on the merged tree, sends the bead back as `rebase`. A rebase that leaves the diff unchanged skips review; a changed one is reviewed again in the same round. A branch that changed after review is not merged.
- Merges run in their own thread, so a long gate does not hold up other sessions.

Tests: 271 passing. Still to do in milestone 5: pull-request mode and epic planning.

## Milestone 5: planning, parallel slots, merge queue, pull requests (2026-11-29)

Built, in addition to the merge queue above:
- Pull-request mode (`remote.py`): the pinned GitHub account (`gh auth token --user`, SSH greeting check; `forge run` stops before any session if it is wrong), the allowed remote actions per role as a table checked in code, the PR description (bead line, summary, changes, acceptance criteria) and the review comment (heading with outcome and round, counts and gate, blocking findings, non-blocking findings, evidence table), all passed on stdin. forge pushes, opens the PR, posts the review, force-pushes with lease after a rebase, notices the human's merge, closes the bead and fast-forwards the primary checkout. No session gets a token.
- Planning (`planner.py`, `forge plan`): `forge plan <epic>` queues a planner session (Opus 5.5 at high effort by default) on the epic's own branch. It either keeps the epic as one bead on the hard tier, or commits contracts and returns pieces. `forge plan show`, `approve`, `reject`. Approved pieces become child beads with their own gate, no model review, and the epic branch as base; they run in parallel coder slots and merge into the epic branch through the merge queue. When all are merged, one integration review on the strong route checks the joins, then the epic merges like any bead.
- Parallel coder slots were already in milestone 2; tests here show two beads coded at once and merged one after the other, and a conflict between them resolved by one rebase.

Tests: 304 passing.

Not verified here (in the smoke test): real `gh` output shapes beyond `pr create` printing a URL and `pr view --json number,url,state,mergeable`.

## Milestone 6: Telegram, watch, stats, eval, init/update/doctor/layout/migrate (2026-11-29)

Four of these were written by Sonnet subagents from written briefs (`docs/notes/module-conventions.md` holds the shared rules), then reviewed and wired in here; the judge evaluation was written in the main session.

- **Telegram** (`telegram/`): `Notifier` (silent or with sound, 4000-character cut, `retry_after`, decision messages recorded in `sent.jsonl` with mode 0600, token never shown) and `Replies` (long poll, both chat and sender must match, atomic offset, single-reader lock, 409 back-off; a reply becomes `forge decide`, or plan approve/reject). `forge run` reports every state change from the event stream and starts the reply reader itself. `forge telegram check|send|listen`.
- **Watch** (`watch.py`): `forge watch` follows all running sessions (one line per tool call, classified as in watch.py), `--file` replays a forge log, an old loop-engineering log or a bare engine stream, `--summary`, `--tui`, `--json`. `forge queue [--watch]` is the queue view (queue.sh), with blockers. `forge events [--follow]`.
- **Stats** (`stats.py`): cost per bead, tier and role; turns per session; review rounds; rulings and how often the human overruled the judge; proposed and demoted findings; promotions; rate-limit waits; sessions by outcome.
- **Eval** (`evaljudge.py`): `forge eval judge` with a spend cap, on 56 hand-labelled findings.
- **Setup** (`setup/`): `forge init` (all checks before any change; git, uv, ruff, pytest, bd, forge.toml, precedents, interactive sections, worktrees, version stamp, first gate run), `forge update` and `--check` (drift; all checks before any change; commits nothing), `forge doctor` (tools needed by the routes in use, bd, worktrees, GitHub account and SSH greeting, local model and tunnel, fw, Telegram, sandbox, drift, usage sources), `forge layout` on the current `herdr-app` CLI (safe to run again), `forge migrate` (dry run by default; reads `.loop/project.md` or `loop.toml`, reuses the old worktrees, never deletes `.loop/`).
- The interactive section for `CLAUDE.md`/`AGENTS.md` (2.9 KB), between `FORGE INTERACTIVE` markers; an old `LOOP INTERACTIVE` block is replaced.

Found by running against the real tools, and fixed: `forge init` skipped its commit because `bd init` commits first (`docs/notes/bd-init-makes-a-commit.md`); tests could reach the real `agy` through the usage probe (`docs/notes/tests-must-not-reach-real-clis.md`).

Not verified here: `forge layout` has only been run with `--dry-run` against the real Herdr listing; how Herdr reports a renamed or an ended pane is assumed (listed in the code's comments). Run `forge layout --dry-run` first.

## Milestone 7: end to end, and what to run on the Mac (2026-11-29)

- `tests/test_e2e.py` drives the CLI as you would: `forge plan`, `forge run --once`, `forge plan approve`, `forge run --once`, `forge findings list`, `forge followup`, `forge done`. One epic is planned into a trivial piece (which runs on the "local model", a fake Ollama endpoint) and a standard piece; a separate standard bead fails round 1, is fixed and passes round 2; the epic's integration review raises a finding the judge rules non-blocking; everything merges. It runs on the fake `bd` (12 s) and on the real `bd` 1.3.4 (90 s); both pass.
- `forge route` (milestone 8a) was built here too, because it only touches routing: `forge route`, `forge route set <role>[.<tier>] <spec>`, `forge route clear [<role>]`, `forge route menu [<n>]`.

Tests: 604 passing (11 of them on the real `bd`), in about two minutes.

### Commands for you to run on the Mac

Install forge as a command (once; editable, so `git pull` updates it):

    uv tool install --editable ~/forge
    forge --version

**1. Smoke test** (real sessions; capped at 4 sessions and about $3; a throwaway project, never `~/projects/sandbox`):

    ~/forge/scripts/smoke.sh --setup-only    # optional first: makes the project, starts no session
    ~/forge/scripts/smoke.sh                 # one standard bead on Claude
    ~/forge/scripts/smoke.sh --local         # also one trivial bead on the PC's model (needs the tunnel)

What it tells you: whether Claude Code accepts the generated settings file, whether `uv run` works inside the sandbox, whether a session calls `forge handoff` from the short prompt, and what a bead costs. If a session cannot write where it must, the quickest switch is `[engines.claude] sandbox = "off"` in that project's `forge.toml` (the deny rules stay); please note what was refused so the allow-list can be fixed.

**2. Judge evaluation** (real sessions; capped):

    cd ~/forge
    forge eval judge --dry-run                         # shows the cases and the first prompt; no model call
    forge eval judge --max-usd 5                       # with the shipped precedents
    forge eval judge --max-usd 5 --precedents none     # without them, for an honest comparison

**3. Moving the sandbox project** (when you want to; nothing here has touched it):

    cd ~/projects/sandbox
    forge migrate                # a dry run: says what it read and what it would write
    forge migrate --apply --precedents ~/forge/src/forge/data/precedents.seed.md
    forge doctor
    forge layout --dry-run       # then without --dry-run
    forge run

## Milestones 8 and 9 (2026-11-29)

- **8a** `forge route` (show, set, clear, menu, `--dry-run`; a manual override outranks a usage-based swap but not a hard limit, D41). **8b** `forge service install|uninstall|status` (launchd; no token in the plist; `forge run --service`), `forge layout` safe to run again. **8c** the skills forge-init, forge-refine, forge-status (`skills/` links to `src/forge/skills/`) and `forge skill install|uninstall|status`.
- **9** all thirteen features: lessons file (`forge lessons`), tests-first proof (`[tests]`), mutation testing for hard beads (`[mutation]`, off by default), spec check before a bead starts (`forge assign`, `forge spec`, `[spec]`), flaky-test rerun and list (`forge flaky`), gate on a moved base branch (`[project] gate_main`), context packs, budgets with a shared ledger (`forge spend`, `[spend]`), `forge run --dry-run` with a forecast, `forge inbox`, `forge show <bead>`, `forge pause|resume|drain|stop` and quiet hours (`[quiet]`), secret scan at handoff, merge and push. The decisions are D47 to D59.
- From the milestone 5-7 review: a rejected plan's replacement was discarded; an epic could integrate with a piece missing; an epic branch could be moved under a worktree; the "same diff" check ignored whitespace; non-JSON `gh` output stalled the loop; Telegram sends blocked the loop. All fixed with tests.
- Nothing was installed on this Mac: the service, the skills and the layout were tested with a temporary HOME and fake `launchctl` and `herdr-app`. `forge layout --dry-run` was run once against the real Herdr listing (it reads, and runs no step).

## Milestone 10: the parity check (2026-11-29)

`docs/PARITY.md` has 185 rows: the feature inventory, the 36 old test files and their helper, every `LOOP_*` switch of `run.sh`, every `swap.py` command and flag, `watch.py`'s modes, `queue.sh`, the Telegram scripts, setup, and the `ralph` scripts. `tests/test_parity.py` fails when a row has no forge equivalent or no proof, when a proof names a test file, command or setting that does not exist, and when one of the old switches, commands, flags or test files is missing from the page.

Result: 182 rows have a forge equivalent with a test behind it (many with a changed mechanism, which the row says). **Two abilities are not kept and one default differs**; all three are in `docs/QUESTIONS.md`:
1. Auto-swap no longer moves a role only because coder and reviewer share a provider (question 3).
2. `~/.ralph-local-enabled` is gone; the routing table decides who uses the local model (question 2).
3. A local bead falls back to the cloud by default when the PC is off; `[local] fallback = "wait"` gives the old behaviour (question 2).

Added for parity along the way: `fw` as an engine, `/simplify` and a review skill per tier, config reload without a restart, `current-<slot>.jsonl` links, `forge config get|roles|export`, `forge status --watch`, `[paths] logs`, `forge stop [--force]`, `forge watch --replay`, `forge route ... --dry-run`.

The table was written against loop-engineering at `eaa45d2` and checked against `5b450a1` (`feat/loop-swap-toml`), which appeared on the Mac during the build.

### Milestones 8-10 review (fresh-context verifier) and fixes

A fresh reviewer probed the new features and audited the parity table row by row. Confirmed bugs, all fixed with a test each:
- `forge stop --force` signalled whatever pid was left in `run.lock`; the probe killed an unrelated process. Now it signals only while a `forge run` holds the lock, and a stopped run erases its pid.
- A mutation run that raised was started again on every pass and held every merge behind it; the same for a gate on main that raised. Both are now recorded once for that commit and reported.
- The tests-first proof crashed the handoff when its scratch folder could not be made, called a moved test file "not proved", and ran without the project's setup, so a test could fail on the base for a missing environment and count as proof.
- An added line starting with `++ ` hid the rest of a file from the secret scan. The scan also passed when git failed; it now refuses. The generic rule flagged ordinary names (`tokenizer`, `secret_name`, `password_hash`) and plain-word values; it is narrower now.
- A bead that could not be parked for its budget was announced as parked, with sound, on every pass.
- Smaller: under launchd `forge stop --force` was undone 30 s later (now a clean exit); a timed-out gate on main was silent; the wait message for a hard bead named the wrong reset when the weekly window was the full one; `forge inbox` answered a spec park with `forge decide`, which skips the spec check; reinstalling the service raced launchd.
- Parity: `watch.py --replay` and `swap.py`'s flags had no row; three rows cited a test file with no test of that behaviour. Rows and tests added.

Two more defects were found while writing this log, not by the reviewer:
- **`forge layout` would have built its panes again on every run on the real Herdr.** `herdr-app ls` does not show a pane's name; the name is in Herdr's saved layout. Found by reading the working restore-spaces script and the real listing (reads only). See `docs/notes/herdr-pane-names.md`.
- **A command typed inside a worktree became a second project** with its own state folder and lock, because every worktree carries a copy of `forge.toml`. See `docs/notes/worktrees-carry-forge-toml.md`.

Not acted on, and why: budgets ignore sessions without a known price, pick the route before applying the cap, and can be passed by sessions already running (QUESTIONS.md, question 8); a flaky pass whose failing test names scroll out of the gate's last 60 lines is rerun but not listed.

### The change `/restore-spaces` needs

That skill is outside this repository, so it is not edited. Today its `restore.py` rebuilds the sandbox space from `SPACES["loop"]`: watchers, queues, and the two loops (`ralph-auto` for Ralph, `run.sh` for Alice). Once `~/projects/sandbox` is migrated (`forge migrate --apply`), make these two edits in `~/.claude/skills/restore-spaces/`:

1. In `restore.py`, add this function and call it for the `loop` key at the top of `restore(key)`:

       def restore_forge(folder):
           """The forge project's panes: forge layout builds what is missing and leaves the rest."""
           r = subprocess.run(["forge", "layout", "--project", folder], capture_output=True, text=True)
           print("   " + (r.stdout + r.stderr).strip().replace("\n", "\n   "))

       def restore(key):
           if key == "loop":
               print("== sandbox (forge)")
               restore_forge(SBX)
               return
           ...

   and delete the `"loop"` entry's `panes` (the `ralph-auto`, `run.sh`, `watch.py` and `queue.sh` commands), which must not be started again once forge runs the project. `DRY` should pass `--dry-run` to `forge layout`.
2. In `SKILL.md`, replace the sandbox line with: "**sandbox** (`~/projects/sandbox`): `forge layout --project ~/projects/sandbox` makes the space `sandbox` with a tab `forge`: `forge run`, `forge watch` and `forge queue --watch`. It is safe to run again; add `--restart` when the `forge run` pane is there but forge is not running."

Close the old `control` and `sandbox loop` tabs by hand the first time; `forge layout` adds its own `forge` tab to the existing `sandbox` space and does not touch other tabs. If you would rather not depend on Herdr at all for the loop, `forge service install` in `~/projects/sandbox` starts `forge run` at login, and the layout then only shows it (`forge watch`, `forge queue --watch`).

## State at the end of the build (2026-11-29)

`scripts/check.sh` on the last commit: ruff format and lint clean, mypy strict clean on 69 source files, **1043 tests passed** (real-`bd` tests included). Every milestone of the brief (1 to 10) is built. Open questions with the answers that were assumed are in `docs/QUESTIONS.md`; ideas that are not decided are in `docs/ROADMAP.md`.

What only a real run can show (nothing here started a model session):
- Whether Claude Code accepts the generated sandbox settings and `uv run` works inside the sandbox (the smoke test shows it).
- The wording of a real Codex or agy rate-limit reply, and real `mutmut` output (the parsers are written from documentation).
- `codex exec review --base ... "<prompt>"` and real `gh` output shapes in pr mode.
- `forge layout` creating panes on the real Herdr (only `--dry-run` was run there), and how Herdr lists an ended terminal.
- `forge service install` on the real launchd.

Honest notes: before a guard was added to the tests, two test runs and one manual `forge route` on a scratch project reached the real `agy -p /usage` (a usage query, not a session). One commit (`1fb7000`) was pushed with a lint error and fixed in the next.

The commands to run first are under "Commands for you to run on the Mac" above.

## First real runs on the Mac (2026-11-29, evening)

The user asked for forge to be set up and the real tests run. `uv tool install --editable ~/forge` put `forge` on PATH. Everything below started real sessions; costs are forge's estimates.

| Test | Result |
|---|---|
| `scripts/smoke.sh` (one standard bead, Claude codes and reviews) | Passed. Coder 10 turns, reviewer 4 turns, merged to `main`; 2 sessions, $0.30. `uv run`, `git commit` and `forge handoff` worked inside the sandbox. |
| Sandbox probe (one Haiku session with a session's own settings file) | A write outside the worktree, `ls ~/.ssh` and `curl https://example.com` were all refused; a write inside worked. |
| Second smoke project, standard bead with `forge route set reviewer.standard codex` | Passed. Sonnet coded, real Codex reviewed (`codex exec`, structured findings parsed), merged. Codex reports no cost, so the session shows "cost unknown". |
| Same project, trivial bead on the local model | Passed after one fix (below). `qwen3.8:27b` on the PC wrote a failing test, then the code (23 turns, 1m16s, $0); Sonnet reviewed; merged. |
| `forge migrate` in `~/projects/sandbox` (dry run) | Refused, correctly: the old `run.sh` loop is running there. Nothing was changed and the loop was left alone. |
| `forge layout --dry-run` on the real Herdr | Prints the six steps it would run. The real run was not done. |
| `forge service install` on real launchd | **Not run.** The permission system of this session refused it. Still untested. |

What the real runs found, all fixed and tested:

- **Sessions could see the claude.ai connectors.** The first session's tool list held Google Drive, Docs, Sheets and Slides tools, and the tools that message other sessions and start cloud agents. The sandbox does not cover those. forge now starts Claude Code with `--strict-mcp-config` and refuses those tools; `[sandbox] mcp = true` turns MCP servers back on. Later real sessions list no `mcp__` tool. (D60; QUESTIONS 10; a PARITY row.)
- **The spec check parked "Add a VERSION constant"** for not naming a supported range. A `tier:trivial` bead no longer needs one.
- **A new project's tests could not import a module at the project root**; the first coder had to add the pytest setting itself. `forge init` now writes it for a project it creates.

Still not shown by any run: a review that returns findings and the judge ruling on them inside the loop (both smoke beads passed in round 1), pr mode against real `gh`, real rate-limit replies from Codex or agy, real `mutmut` output, agy as an engine, `forge layout` for real, and the launchd service.

### The judge evaluation, run for real

`forge eval judge` replays 56 findings you ruled on (27 "fix", 29 "accept") through the judge on Opus 5.5. Four runs, about $3 each (forge's estimate):

| Run | Agreement | Blocked, of the 27 you said to fix | Let pass, of the 29 you accepted |
|---|---|---|---|
| Title only, shipped precedents | 29 of 56 (52%) | 4 | 25 |
| Title only, no precedents | 31 of 56 (55%) | 8 | 23 |
| Full spec (`--specs`), shipped precedents | 32 of 56 (57%) | 6 | 26 |
| Full spec, revised precedents | 37 of 56 (66%) | 16 | 21 |

What this shows:

- **The judge as first shipped was far more lenient than you.** It would have let through about four of every five findings you sent back. Always answering "not blocking" scores 52% on this data, so the first three runs are no better than that.
- **The first two runs were a weak test, by my own harness's fault:** the judge saw only each bead's title. `--specs DIR` (new) reads each bead's description, design and acceptance criteria from a project's tracker; it only reads. The spec alone did not change the picture.
- **The cause was the shipped precedents.** They summarised only your "accept as is" rulings (inputs outside the range, synthetic feeds, unusual settings), and the judge cited them against findings of the same kind that you had blocked. I added the rules your "fix" rulings show: a value the program accepts and then crashes on; a hang, lost reply or stale state in firmware, a protocol or a transport; a regression; and a later-round finding is ruled like any other.
- **The last figure flatters the judge.** The revised precedents were written from these same 56 rulings, so 66% is an in-sample number. The trade is real too: it now blocks 8 findings you accepted, up from 3.

So the judge is not yet a reliable stand-in for you. `forge stats` reports how often you overrule it, and each `forge decide` adds your ruling to the project's precedents; QUESTIONS 11 has the decision this leaves you.

To repeat it: `cd ~/forge && forge eval judge --specs ~/projects/sandbox --max-usd 5` (add `--precedents none` to see the judge without the rules).

Estimated spend of all the real runs in this section: about $13 ($0.56 for the three smoke beads and the probe, $12.37 for the four evaluations).

## After the first runs: research and a three-stage plan (2026-11-29)

The user asked for research on judge strictness and on usage, time and code quality. Three research passes ran; the plan they approved has three stages: (1) cheaper sessions and honest measurement, then migrate the sandbox; (2) a panel of three cheap judges whose split votes are held for the user, nearest past rulings in the judge's brief, a cheap fix round, and "no repro, no block"; (3) code-quality guards and a trial gate that runs during the review. Decisions: a split vote is held for the user; about $15 estimated spend for measurements.

### Stage 1: cheaper sessions (done)

Measured with `scripts/measure-prefix.sh` (one-turn Haiku sessions, about a cent in all):

| Session started with | Tokens in the first request |
|---|---|
| the flags forge used until now | 21,964 |
| the coder's six tools | 9,282 |
| the same, git instructions and auto-memory off | 7,650 |
| the reviewer's four tools | 7,066 |
| no tools | 3,334 |
| no tools, a short system prompt (judge) | 1,187 (1,677 with the output schema) |

A second worktree read 7,200 of 7,595 tokens from the first one's cache, so sessions share the prompt once the tool list is the same. Codex: 19,487 tokens per request today, 15,179 with the user's config ignored and the listings off.

Real runs before and after (`scripts/smoke.sh --local`, the same two beads):

| | Before | After |
|---|---|---|
| Standard bead, coder + reviewer on Sonnet | $0.30 | $0.15 |
| Trivial bead's review on Sonnet | $0.12 | $0.04 |
| Local coder, wall time | 76 s | 36 s |
| One judge session on Opus | about $0.15 | about $0.07 |

Also in this stage: `sessions.jsonl` records what each session sent (cache written, cache read, not cached, the first request's size, the usage windows), and `forge stats` prints it per role; the reviewer reads the precedents and confirmed lessons; `forge eval judge` reports kappa and how many of the judge's blocks the human wanted, takes `--judge <spec>` to replay on another model, and has `forge eval compare` (two saved runs) and `forge eval panel` (saved runs voting together).

Not done as planned: skipping the trial-merge gate on an unchanged tree (DECISIONS D63).

Estimated spend of this stage's real runs: about $0.45.

### The sandbox is migrated (2026-11-29)

With the user's go-ahead the two idle `run.sh` processes of the old loop were stopped (no bead was in progress) and `forge migrate --apply` ran in `~/projects/sandbox`, then `forge update` (merge worktree, version stamp). The setup is committed there as `2afd171`, not pushed. `forge doctor`: 0 problems. 14 open beads, none assigned to an agent, so `forge run` starts nothing until a bead is assigned. The standard tier kept the old pairing (Codex codes, agy reviews); the other tiers use forge's defaults. `.loop/` is still there.

### Stage 2, first part: past rulings and a held-out test of the judge

Built: `.forge/rulings.jsonl` (`src/forge/rulings.py`), a BM25 lookup of the past findings most like the ones being judged, shown to the judge with the ruling and the human's words; `forge precedents cases | nearest | import`; `forge eval judge --rulings`, which shows the judge the similar labelled findings of the other beads and never the bead under test.

Held-out results (full spec, no written precedents, nearest past rulings from other beads):

| Judge | Agreement | Kappa | Blocks, and how many the labels say fix |
|---|---|---|---|
| Haiku 5.5 | 27 of 52 (52%) | 0.05 | 36, 18 |
| Sonnet 5.5 | 33 of 56 (59%) | 0.16 | 10, 7 |
| Opus 5.5 | 29 of 55 (53%) | 0.08 | 14, 8 |
| Sonnet + Opus, where both agree (44 of 56) | 57% | 0.19 | 7, 6 |
| All three, where all agree (20 of 56) | 65% | 0.33 | 6, 5 |

No judge, alone or in a panel, matches the labels on unseen beads better than chance. The 66% of the earlier run was the precedents fitting the labels they were written from. One pattern is stable across runs: a "blocks" ruling matches the labels far more often than a "not blocking" one.

**The labels themselves are not a sound answer key.** The user said that much of the time they clicked what the interactive assistant recommended. So these numbers measure agreement with past recommendations, not with a considered human ruling, and the panel design is not decided by them. Next: a test on unseen beads with an objective ground truth, and judges from other model families. The panel, the hold state and the rest of stage 2 wait for that.

Estimated spend of these runs: about $2.05.

### Research after the held-out test: what replaces the opinion judge (2026-11-29, proposed, not built)

A fourth research pass, prompted by the user's remark that the old rulings were often a click on the assistant's recommendation.

- **The old labels are anchored.** In one study annotators shown a model's suggestion agreed with it 81-87% of the time against 40% without, and scoring the same model against those labels raised its F1 from 0.47 to 0.79 (arxiv 2507.15821). So the 56 rulings are not an answer key and nothing should be tuned to them.
- **No published benchmark scores a judge of review findings.** The sound ground truth others use is a test: one that fails before a fix and passes after (c-CRAB, arxiv 2603.23448).
- **This works on the sandbox history.** In a scratch clone, the tests added by commit `e237eee` were run against the commit before the fix (`945acdd`): 15 failed, among them the test for the oversized `--scale` finding that every judge had ruled not blocking.
- **Other model families help less than hoped as opinion judges.** When two models are both wrong they pick the same wrong answer 60% of the time (arxiv 2506.07962); a mixed panel of three found no more known bugs than three runs of one model (66.8 against 68.0 recall, arxiv 2610.13668). A judge is clearly worse on code from its own family (Gemini 72.9% on its own code, 90.5% on Claude's, arxiv 2507.10535). So: never let the coder's family check its own work; do not expect a mixed panel to fix an opinion judge.
- **Running code beats voting.** Ten reviewers unanimously endorsed a bug that one executed test refuted (arxiv 2604.19049). The caveat: a test written from a description often fails for the wrong reason (46-63% fail on the buggy code, 17-22% also pass after the real fix, arxiv 2406.12952), so a repro must also be run on the base commit and must pass after the fix.

Proposed design: a finding blocks only with a failing test that forge runs on the branch and on the base (regression: back to the coder; fails on both: follow-up bead; new behaviour: a model of another family checks only that the test asserts something the spec says). The test goes to the coder and into the gate, and round 2 passes when it passes. What a test cannot reach (races, timing, hardware) goes to an opinion panel of different families where any "blocks" with a cited code path blocks. A question to the human shows the test and records the answer before any recommendation.

Proposed test on unseen beads: planted defects in merged sandbox tickets with a held-out test as proof, each paired with the same claim on the clean diff, plus real fixed defects from the history. A first slice of 20 pairs is estimated at $8-10; the full protocol at $50-100.

### The 20-pair test with an objective answer key (2026-11-29/30)

`forge bench` (new) took 20 merged sandbox tickets. In each it planted one defect on a line the ticket added, chosen so that the ticket's own tests catch it and the rest of the suite does not; those test files were then removed. Each ticket gives two items: the tree with the defect and the clean tree. A model (Sonnet, Codex and Gemini in turn) wrote the finding for each defect as a reviewer would. The same finding is true of the first tree and false of the second.

| Setup | Blocked the real defect | Blocked the false claim | Cost (est.) |
|---|---|---|---|
| Verifier on Sonnet: must write a failing test, forge runs it | 19 of 20 | 0 of 20 | $3.48 |
| Verifier on Codex | 19 of 20 | 0 of 20 | plan usage |
| Opinion judge, Gemini | 18 of 20 | 2 of 20 | plan usage |
| Opinion judge, Codex | 17 of 20 | 1 of 20 | plan usage |
| Opinion judge, Opus 5.5 | 16 of 20 | 1 of 20 | $1.84 |
| Opinion judge, Sonnet 5.5 | 16 of 20 | 0 of 20 | $0.96 |
| Opinion judge, Haiku 5.5 | 16 of 20 | 1 of 20 | $0.06 |
| Opus + Codex, either blocks | 19 of 20 | 2 of 20 | |
| Opus + Codex, both block | 14 of 20 | 0 of 20 | |

What it shows:

- **Running code is the best judge.** Every proof was sound: each failing test failed on the defect and passed on the clean code, and no verifier produced a failing test for a false claim. The one defect neither verifier proved (`sbx-6ja.62`) changes a constant that gives the same pixel on the panel; all five opinion judges also let it pass. It is arguably not a defect.
- **Opinion judges are good at "is this claim true", not at chance.** 80-90% of real defects blocked, 0-10% of false claims. The chance-level result of the replay was the old rulings, not the judges.
- **Voting does not fix an opinion.** Three judges from two families blocked the same false claim (`sbx-6ja.60`); the verifiers refuted it by running the code. The three Claude models missed the same two real defects that Codex and Gemini caught, so a second family adds something, at the price of more false blocks.
- **The model in the judge's seat hardly matters.** Haiku matched Opus at a thirtieth of the cost. No judge did worse on findings written by its own family.
- **A literal "does the spec say so" check is harmful.** Used as a gate on the proofs, it rejected 13 of 19 sound ones on Codex and 11 of 19 on Sonnet, because specs do not mention such details. It is not in forge.

Limits: 20 pairs give about ±20 points, so the judges cannot be ranked against each other. The defects are one-line mutations and the finding points at the right line. Removing a ticket's whole test file leaves the visible tree with fewer tests than a real review sees. The test measures whether a claim is true, not whether a true one is worth fixing.

Estimated spend of this test: $6.78 on Claude; Codex and Gemini ran on their plans. To repeat it: `forge bench build --repo ~/projects/sandbox --dir <folder>`, then `claims`, `judge`, `verify` and `report` with `--model`.

### Built: a finding blocks when a test proves it

`src/forge/repro.py` (DECISIONS D65). The reviewer attaches a new test file to a P0. forge runs it on the reviewed commit and on the base: passes on the base and fails here, the finding blocks with no judge; fails on both, a follow-up bead; cannot run on the base, the judge rules with the proof attached; no test or a test that does not fail, listed and not blocking (`UNTESTABLE:` still reaches the judge). The coder gets the test with the finding. From round 2 forge runs its own kept copy, so an edited test does not count, and when the kept tests pass the round ends with no reviewer session. 12 end-to-end tests on fake engines; no real bead has gone through it yet.

## Real work, the scheduler and the tester (2026-11-30)

The user's direction: the app is for them and family first, it merges on its own and stops only for questions, the aim is the most work done before any limit is hit, and the interface can start soon.

### A real six-bead run

`~/projects/gradebook-trial`: a grade calculator (course file, weighted grade, drop-lowest, a what-if solver on the hard tier, a version constant on the local model, a command line), six beads with dependencies, two coder slots. Details in DECISIONS D72. In short: all six merged, 121 tests pass, about $2.55 estimated on Claude for 21 sessions. forge stopped for one question, and it was a good one (my spec named an example file it did not contain). Three bugs in forge were found and fixed.

Of the two findings the reviewer proved on standard beads, one was a real defect (NaN weights slipping past validation) and one was an absurd input (scores of 1e308) that the reviewer called unrealistic and the judge still blocked. A test proves a finding is real; it does not say the finding is worth fixing. That call is still a judgement, and it depends on what the spec says is supported.

### Built

- **Usage scheduler** (`[schedule]`, DECISIONS D68): each coder, reviewer, judge or tester job goes to the provider with the most room left for the time its windows still run; a check never runs on the provider that wrote the code, and the coder not on the one that wrote the tests, while another has room.
- **Tester role** (`[tests] tester`, DECISIONS D70): tests are written first by another session; the coder may not change them.
- **Promotion from the second failed round**, Codex reviews as a plain exec, neutral shipped precedents (D71).

### The tester and the scheduler on real beads

Three more beads in the same project (letter grades, the letter in the report, a CSV export), two of them in parallel:

- The tester (Sonnet) wrote one test file per bead in about 40 seconds and $0.15.
- The scheduler gave the coders to Gemini, because Claude had written the tests, and the reviews back to Claude, because Gemini had written the code.
- **All three passed review in the first round** and merged; 201 tests pass on `main`. Without tests written first, three of the five reviewed beads of the earlier run needed a second round. Three beads are too few to call this an effect.
- One finding was proved by a test that also fails on the base: forge filed a follow-up bead on its own. One could not be accepted as proved, because the reviewer wrote its test over the file of an earlier bead's proving test; each proving test now gets a name tied to its bead.
- Gemini was chosen although it had little room left this week (headroom 0.28). The different-provider rule now yields when the others have less room than `[schedule] cross_min_room` (0.5).

Totals for the trial project: 9 beads merged, 30 sessions, $3.32 estimated on Claude plus 6 Codex and Gemini sessions without a price; forge stopped for the human once.

### The app's first screen

`forge ui` serves a page on `127.0.0.1` (`src/forge/ui.py`, `src/forge/data/ui.html`, standard library only): what needs you (with an answer box for a question and a button for merged work), what is running, the usage left per provider, spend, the beads and a live feed. It is a view over `status`, `inbox`, `stats`, the usage windows and the event stream; a change needs the token the page was served with. Tried against the running trial: it showed both Gemini sessions and the six merged beads. Not yet looked at in a browser by a person.

### The app screen, rebuilt after the user looked at it (2026-11-30)

The user's reaction to the first screen: useful but bland and spread out. What they want is one screen like the old loop's panes: a panel per agent with what it is working on, the important figures, a way to talk to an agent to plan and start projects, clear "needs you" cards, a clear view of who has what and what is finished, and every project in its own GitHub repository automatically.

Built (`src/forge/ui.py`, `src/forge/data/ui.html`, `src/forge/github.py`):

- **The team**: one panel per agent (Tess, a Ralph per coder slot, Alice, the Judge; the Planner once it has worked). A working panel shows the bead, the model, the time and the agent's last steps live; an idle one shows what it did last and its totals.
- **Beads**: a board with five lanes (Queued, Building, In review, Needs you, Done); a card says who is on it and what they are doing.
- **Top bar**: start and stop, usage left per provider and window, beads merged, how many passed their first review, spend and cost per merged bead.
- **Needs you**: a question card says who asks, about which bead, the question, what the bead asks for (folded), and what happens after the answer. Merged work is one compact list. A follow-up forge filed can be assigned from its card.
- **Plan with forge**: a chat with a planning helper (a Claude Code session that is resumed for each message, with the tools to read the project and run `bd` and `forge`, and no tools to edit files). It writes beads with the person and assigns them when told to.
- **GitHub**: `forge init` creates a private repository for a new project with `gh` (unless `--no-github`), `forge github` does it for an existing one, and in local mode forge pushes the base branch after every merge (`[ship] github`, `[ship] push`). A failed push is recorded and never holds a merge.

Checked for real on the trial project, with screenshots from headless Chrome: the live panels with a tester and with a Codex coder, a real question card, an answer sent through the page's action, the run started from the page, and one real chat exchange ($0.07). The real question was a tester test that contradicted the spec; it showed that a decision by the human has to unlock the tester's tests for the coder, which it now does.

Not done for real: creating a GitHub repository (tested against a fake `gh` only; no repository was created on the user's account).

## A roomier screen, answers to click, one app (2026-11-30)

The user looked at the rebuilt screen and asked for: a GitHub repository for `gradebook-trial`, a hammer-and-anvil logo, a fix for "Assign it", answers to click in place of typing, a less cramped layout, and a review of the whole project. Their choices: the focus layout, follow-ups ask with one click, a question shows the agent's pick. The plan had six stages; this section covers stages 0 to 4.

**The GitHub repository.** `forge github` in `gradebook-trial` created a private repository on the user's account and pushed `main`; local and remote heads match. This was the first real use of that code and it worked as written. A push after a merge has not been seen for real yet (a dry-run push is accepted).

**The screen** (`src/forge/ui.py`, `src/forge/data/ui.html`, `src/forge/describe.py`):

- A question is the first thing on the page, as a wide card with the answers as buttons, the agent's pick marked with its reason, and "Something else" for the person's own words.
- Working agents get large panels with eight log lines; idle ones are a row of chips.
- The right side is the planning chat alone, full height. The helper ends a question with answers to click.
- Beads are in four lanes; a bead that waits on the person stays in its lane, marked. The merged list is gone.
- A bead opens in a side drawer: what it asks for, who worked on it and at what cost, the findings, the commits (linked to GitHub), and its history in plain words. Activity and Setup open in the same drawer.
- The figures moved from the top bar to the Beads heading. Type is 15 px, nothing under 12.5 px. The bar stays put and the two columns scroll on their own; a narrow window stacks them.
- The logo is a hammer on an anvil, in the bar and as the tab icon.

**Answers** (`src/forge/questions.py`): see D77. Telegram lists them by number and takes a number as the reply.

**Follow-ups** (`src/forge/review.py`): see D79. The bare follow-up of the trial (`gb-q71`) was completed and assigned from a copy of the project with one click; the original is left for the user.

**The app** (`src/forge/registry.py`, `Hub` in `ui.py`): see D83.

**Checked for real**, on a scratch copy of the trial project and a fresh project (no repository was created for either):

- A tester given a bead whose description and criteria disagree asked which is right, with two complete answers and a reasoned pick, in ten seconds. Answer one was clicked through the page's action; the tests were written to it, Codex coded it, Claude reviewed it, and it merged in two minutes ($0.24 estimated plus one Codex session).
- A project was created from the page's action. The helper asked two questions with three answers each, showed the bead, created it and (after the fix below) assigned it; the local model coded it for nothing, Sonnet reviewed it for $0.05, and it merged. No terminal after `forge app`.
- With forge's code changed under a running app, the page showed the restart banner; "Restart" brought the app back on the same port on the new code and started the run again.

**Four real bugs these runs found**, each fixed with a test:

1. The tester asked the question the human had just answered (D78).
2. The helper could not assign what the person told it to assign (D82).
3. A completed follow-up pointed at "the test in the description" without adding the test, when the description already named the file.
4. The new page served by a forge started before the update showed nothing useful; it now says how to restart.

**Not done, or not seen for real:** a push after a merge on the real repository; the "allow more money" answer with a real budget stop; Telegram's numbered answers against the real service; the user has not looked at this screen. Opening a merged bead marks it looked over, and my screenshot of `gb-88x` in the real trial project did that to one bead.

Real-model spend for this section: about $1.10 estimated on Claude, plus one Codex session without a price. That is a little over the $1 the plan named. $0.66 of it is the helper's six chat turns (about $0.11 a turn on Sonnet), which is more than a chat turn should cost; a cheaper model for the helper is worth trying.

### Stage 5: code health (2026-11-30)

Done:

- **An end-to-end test on the shipped defaults** (`tests/test_defaults.py`). The shared test settings switch off tests-first, the spec check, proof by test and the scheduler; this test keeps them all. One bead goes from assignment through the tester, the coder, a review with one finding proved by a test and one that fails on the base too, a second round settled by the kept test, the merge and the push; the older defect becomes a follow-up that forge's own check accepts.
- **A page check** (`scripts/ui-check.sh`, `scripts/ui_check.py`). Headless Chrome loads the page against a made-up project with one of everything, and a script added to the page clicks every button. It fails on a JavaScript error, on an action the server refuses, or when a button's action never arrives. Result now: 35 buttons clicked, 13 actions sent, none refused. This check would have caught "Assign it".
- **The page reads only new lines** (`records.Tail`, `Store.events_so_far`): the event stream and the session records are read once and then only for what was appended.
- **Events in plain words in one place** (`describe.py`) for the page and a bead's history; the page's own JavaScript copy is gone.

Not done, on purpose (reasons in ROADMAP.md): splitting `dispatcher.py` into a package, moving the research tools, rotating the event log, and moving the terminal watcher's descriptions.

### Stage 6: a cheaper model for the first try (2026-11-30)

**Built:** `[routing] ladder` (`dispatcher.cheap_first`, `actions.promote`): a standard bead whose tests were written first is coded by a cheaper model first; a failed gate, a failed first review round or stalled sessions move it to the tier's own coder without changing its tier.

**Measured:** two throwaway projects with the same six standard beads (durations, one CSV line, semantic versions, integer intervals, an LRU cache, an expression evaluator), each with a full spec. Every session on Claude, so that each has a price: tester and reviewer on Sonnet in both; the coder on Sonnet in one and on Haiku first in the other. Six beads and not the eight planned, to stay inside the $4 named, once the trial's records showed what a tester and a reviewer cost.

| | Sonnet codes | Haiku codes first |
|---|---|---|
| Merged | 6 of 6 | 6 of 6 |
| Passed the first review | 6 of 6 | 6 of 6 |
| Moved up to Sonnet | n/a | 0 |
| Cost for six beads (est.) | $1.60 | $1.21 |
| Cost per bead (est.) | $0.27 | $0.20 |
| Tester / coder / reviewer (est.) | $0.65 / $0.48 / $0.47 | $0.66 / $0.07 / $0.48 |
| Session time, all six | 460 s | 835 s |
| Coding time, all six | 104 s | 435 s |
| The other arm's tests on this arm's code | 509 of 509 pass | 453 of 453 pass |

Total for the measurement: $2.81 estimated.

What it does not show: how a cheap try fails (none did), anything about beads inside a large existing code base, or anything about Haiku at a lower effort. The tests were written separately in each arm, which is why each arm's code was also run against the other's tests.

**Decided by the plan's rule** (cheaper, no more failed rounds): on by default, D84. **The larger finding** is D85: the coder was never the expensive part.

**Two more things the page check turned up, after it began to hang:**

- The page's data call ran Gemini's usage probe (`agy -p /usage`, up to twenty seconds) whenever that reading had run out, so the screen could stall for that long. The page now gets the last reading at once and the probe runs in the background (`Usage.quota_soon`).
- The check itself handed Chrome its temporary home folder, and Chrome then hung. Chrome now keeps the real one; the check takes under four seconds.

The setup drawer also showed "Checking" for about thirteen seconds each time; it now shows a result from the last five minutes if there is one.

## The first real project: the smart backpack firmware (2026-11-30)

The user's senior-design project, built in its own folder (`~/projects/smart-backpack-forge`, a private repository) so that their learning lab is not touched: ESP-IDF 5.5 firmware in C++ for an ESP32-S3, with drivers written from the datasheets, a screen of panels, a security state machine and power tracking. It was forge's first project that is not Python and not designed by me to be easy.

**Setup** (by the assistant, about an hour): a skeleton that splits all logic and register-level driver code into a plain C++ component tested on the Mac with fake buses, and a thin ESP-IDF layer; a gate of host tests plus `pio run`; nine datasheet digests written by research agents, each fact with its source and a second source; specs for 33 beads with dependencies.

**The run:** 33 planned beads and 3 follow-ups merged in about 4 hours 45 minutes of wall time (14:01 to 18:46, with pauses). 166 sessions: $32.52 estimated on Claude, 65 Codex and Gemini sessions without a price. 24 beads passed their first review, 10 the second, 2 the third. Result: 53 host test programs with 520 test cases, 41 source files that build for the board from clean (flash 395 kB, RAM 73 kB), 15 pictures of the screen, a 56-step bench checklist.

**What needed a person** (the assistant answered for the user, who was studying and asked for that): eleven questions from agents (five of them errors in the specs that a tester caught), nine follow-ups, one bead stuck after three review rounds, one per-bead budget stop, three sessions lost to an API outage, and two raises of the day's cap.

**What it showed about forge**, each fixed with a test unless marked:

1. Two Python-only assumptions (D86).
2. A proving test that cannot run on the fix (D87).
3. forge started the Gemini tool about once a minute (D88).
4. "Allow more money" would have gone to the wrong role (D89).
5. The gate's firmware build skipped source files added after the first build in a folder; a project-side fix (the gate now rebuilds from clean when the file list changes).
6. Not fixed, in ROADMAP: questions with an obvious pick still wait for a person; the day's cap is shared by all projects; nobody is told when a run is finished.

**Not shown:** anything on the board. Nothing was flashed. The checklist in the project's `docs/BENCH.md` is the next step, with the user.

## The lead, and a run that can be left alone (2026-11-30)

**Why.** After the backpack run the person and the assistant went over what forge is for. The conclusion: it is a personal tool for large jobs that run while nobody watches, not a product, and what kept it from being that was the stops. About twenty times in one afternoon the run waited for somebody, and each time the answer was in the project already. The person chose to stop work on the browser app, build the answering into forge itself, and run it in a terminal layout.

**What was built** (D90 to D95):

1. **The lead** (`src/forge/lead.py`, `prompts/lead.md`): a session started for each stop, which returns one decision that forge applies. What it may not decide is refused in code. `forge decisions` lists everything, `forge decisions --follow` is a pane.
2. **`forge lead on|off`**, asked for by the person while it was being built: the lead is a switch that works on a running run, so the same project can be steered by hand or left alone. A bead the person stops by hand is theirs.
3. **`forge lead check`**: one session reads every waiting bead against the plan and lists what would make an agent stop. This replaces the per-bead check that was proposed: with the lead answering, a question costs one short session, so a second session on every bead would cost more than the stops it prevents.
4. **Outages are waited out**, found from the real session logs of the backpack run (`terminal_reason: "api_error"`).
5. **"Nothing left to do"** is said once, also as a macOS notification.
6. **`forge layout`** builds four panes; the README says how to install forge and work with it.

**What the tests cover** (`tests/test_lead.py`, `tests/test_unattended.py`, with stand-in engines; no test calls a model): a question answered and the work going on to review; an answer in the lead's own words; a product question passed on once and then answered by the person as before; forge's own stops (try again is the lead's, dropping is not); one budget raise and no second; follow-ups fixed and closed with a ruling recorded; the limit per bead; a lead that gives no answer twice; decisions that do not fit; the lead off; the switch during a run; the switch refused to an agent session; a bead stopped by hand left to the person; an over-budget bead reaching the lead; the spec check; what counts as an outage; an outage waited out, recorded, and not counted; an outage that never ends; the two "nothing left" notices, once each, and none while waiting on a limit; the desktop notice carrying its text as an argument.

**What the review found.** A fresh session was given the request and the diff, not the reasoning behind it, and wrote 13 tests that failed. All 13 were real, are in `tests/test_lead_review.py`, and are fixed:

1. A question of several lines reached the lead cut to its first line, with the agent's answers gone (the person's inbox had the same fault).
2. A decision was applied although the person had turned the lead off, or had answered and taken the bead, while the lead was reading.
3. The lead could start a bead that fails the spec check, send an epic to a coder as one bead, and answer a "possible secret" stop. These, and every bead forge stops with no answer on offer, now go to the person with no lead session.
4. One outage that cut two sessions used two steps of the waits.
5. The "nothing left" notice was lost for good if bd was busy at that moment.
6. `forge run --dry-run` wrote a decision, and the notice for a bead that keeps stopping was never sent.
7. The second try after an unusable answer was given once per bead, not once per stop.
8. A pick of `true` was taken as answer 1, and `forge lead check` crashed on a malformed problem.
9. `forge decisions --follow` ignored `--bead` and `--last`.

The review also pointed out, without a test, that the lead could close a follow-up the person had asked for (`forge followup` now leaves its bead to the person), and four README statements the code did not back (corrected). One of its points is not fixed and is in the README: the rule that an agent session cannot run the person's commands rests on the session's environment, for every such command, not only the new one.

Fixing these showed one more thing, fixed with tests: with the lead on, every stop still rang for the person and sent Telegram's question, a minute before the lead answered it. A stop now rings only when it is passed on.

**The second review round** (the last: two rounds, then stop) was given the fixes and found seven more faults, again each with a failing test; they are in `tests/test_lead_review2.py` and fixed. Five had one cause. The first round's fix made a stop silent while the lead is on, and some stops then reached nobody:

1. A stop that came back with the same words after it had been passed on (forge's reasons repeat word for word) was hidden from the lead and from the person. A stop is now one occurrence, not a text.
2. While the lead could not get a session (its provider at a limit, the day's budget used up), the stop was kept from the person, for hours. The person is now told once, and whoever comes first answers.
3. Turning the lead off left the stops that were held for it unannounced. They are announced on the next pass, whether it was turned off by the command or in `forge.toml`.
4. Telegram's notifier kept the settings it started with, so a lead turned off in `forge.toml` during a run still held questions back. The run decides now, with the settings it has just read.
5. One unusable answer on a stop the person then answered was counted against the bead's next stop.
6. A follow-up left to the person became the lead's again when its title was reworded.
7. A question that quotes a "Parked by" note was taken for a stop by forge (this fault was older than the lead).

**What could not be tested here:** a real lead session's judgment (every test uses a stand-in that returns a prepared decision); the macOS notification on a real screen; Telegram for real; `forge layout` without `--dry-run`. The first real run with the lead is the backpack's "owner is near" stage.

**Left after two review rounds:** nothing known and unfixed in the code. Known and accepted: an agent session is kept from the person's commands by its environment only (in the README); an outage is recognised only for Claude sessions (in the README); the stops forge makes with no answer on offer ("could not start a session", a failed spec check) always go to the person, although the first of these the lead could arguably retry.

## A terminal that says what forge is doing (2026-11-30, during the first run with the lead)

**Why.** The person opened the terminal layout on the live run and said it was not clear what forge was doing: the panes printed tool calls and state names. They asked for clearer messages, for tabs so that each view has room (an agents tab and a project status tab), and then for a more modern look.

**What was built.**

1. `forge board` (`src/forge/board.py`): the project's status in plain words, fitted to the pane: progress of this run, what needs the person (with what to type for that kind of stop), who is working on which task, what waits its turn and for what, what was finished, what the lead decided, and each subscription's usage as a bar.
2. `forge agent <seat>`: one seat (a coder, the reviewer, the lead): its task, since when, on which model, and what it did as sentences; steps of the same kind become one line; an idle seat says what it did last.
3. `forge layout` builds two tabs: status (board; the lead's decisions; forge run) and agents (one pane per seat). A run started elsewhere gets no second run pane.
4. `src/forge/style.py` paints the plain lines on a real terminal: a rounded frame per section, colour for state, dimmed ids and times. Pipes, logs and tests get the plain lines; `NO_COLOR` turns it off.

**What the tests cover.** The sentences for the commands agents really run; grouping; the board's counts and wording from made-up data and from a project run with stand-in agents; the pane's height; the frames' widths; the layout's steps against a stand-in Herdr, including the earlier single-tab layout.

**What the review found** (one round; a fresh session with the request and the diff): ten faults, each with a failing test, now in `tests/test_board_review.py`, `tests/test_board_cost.py` and `tests/test_setup_layout.py`, all fixed:

1. The board went blank for as long as forge itself merged or checked main (its own jobs have no agent name). The app's page had the same fault and is fixed with it.
2. A step was recognised by words it mentioned: reading the gate script read as "ran the full check", `forge handoff --help` as a handoff, and with forge's default commands every `uv run` as proving a finding. A command now counts when it starts a step of the line.
3. A seat said "working" for ever after forge run had died.
4. The summary miscounted a task the lead was deciding, and told the person to answer a plan with a command that does not work for plans. The hint now comes from the inbox, per kind of stop.
5. A finished task lost its title when eight newer beads had been closed.
6. Gemini's usage was never shown, and showing the board started the `agy` program. A view now only reads what forge run has written down.
7. The board was not fitted to its pane, so its top scrolled away.
8. Two files of the same name were counted as one, and my own test asserted the wrong count.
9. With the earlier single-tab layout present, the advice to close that tab would have ended forge run, and `--restart` put the run pane in the old tab.
10. The lead's seat showed the classifier.

It also measured, on the real project, a board refresh of up to 25 seconds against a 3-second interval: five listings of the beads per refresh, and one lookup per idle seat every two seconds, in the same database the run works in. A refresh now lists the open beads and the merged ones once each, keeps what cannot change, and gathers again only when the project or the set of sessions changed (measured after: 1 to 3 seconds for the board, none for a seat).

**What could not be tested here:** how it looks. The colours and frames were checked by printing them, not by a person at the screen; that judgment is the person's.

## The first run steered by the lead (the backpack's "owner is near" stage, 2026-11-30 to 12-01)

**The task.** Seven beads for the firmware: decide whether the owner's phone is near, the security rule, the pairing window and link rules, keys and views, the screens, the NimBLE link, and the wiring. Five are logic tested on the computer, two are ESP-IDF code only the board can test. The assistant wrote the spec and the beads and a Bluetooth digest, then started `forge run` with the lead on and did not answer anything.

**Before the run**, `forge lead check` read all eight open beads against the plan in one session ($1.35) and found four real problems in the specs, two of them beads that contradicted each other. They were fixed before the work was handed over.

**The run:** 22:21 to 00:55, 2 hours 34 minutes. All seven beads merged and pushed; the gate on main passes from clean (76 host test programs, 45 source files built, flash 703 kB of 1 MB). 36 sessions, every one ended "ok"; $17.39 est. on Claude plus 14 sessions on Codex that have no price.

| | The afternoon (33 beads, the assistant answering) | This run (7 beads, the lead answering) |
|---|---|---|
| Stops that needed an answer | about 20 | 3 |
| Answered by a person or the assistant | all | none |
| Longest time a stop waited | 50 minutes | 15 seconds |
| Passed review in round 1 | 24 of 36 | 5 of 7 |

**What the lead decided** (three decisions, none passed on, about $0.45 in all):

1. A tester found that a bead told it to put the phone's label in a panel the home page does not have. The lead chose, in fifteen seconds, to add a security strip at the bottom of the page and make the six panels shorter, giving the specification as its reason.
2. and 3. Both hard beads ran over their $4 budget between a handoff and its review. The lead allowed each one more $4, once, saying why the work was worth finishing. This is the stop the assistant had to sort out by hand in the afternoon (D89).

**What the lead got wrong, found by a person looking:** decision 1 was reasonable on paper and made the home page worse. With shorter panels the large values run into the panel titles, and the review passed it, although the bead's criteria said that no text may overlap "checked by looking at the pictures". The assistant saw it in the pictures after the run and filed a bead with criteria a test can measure. Two lessons: a criterion that says "look at it" is not checked by anybody, so what a picture must satisfy has to be a test; and a lead's choice about how a screen looks is the kind of decision the person may want to see, even when the specification gives an answer.

**Other things the run showed:**

- The beads no test can prove (the two ESP-IDF ones) again went round most: four and three review rounds, each round with new findings proven by tests of the logic around them. They are also where the money went ($13.50 of $17.39).
- forge handled a merge that passed on its branch and failed once merged with main (other beads had changed main): back to the coder, brought up to date, reviewed again, merged. Nobody was needed.
- The notice at the end said "1 thing waits for you … nothing else can go on until then" about a suggestion that had been put aside on purpose. When everything assigned is merged and only suggestions wait, it should say that the run is finished.
- Budget warnings ring for the person although the lead answers the stop that follows.
- The "tests failed first" proof cannot run inside a session's sandbox (see ROADMAP).

**Not shown:** anything on the board or on a phone. The Bluetooth digest found no promise from Apple or Google that a phone connects, or comes back, to a paired device like this without an app; that is the first thing for the bench.

## From an idea to a spec, and three leaks from the first lead-steered run (2026-12-01)

Planned from two sources: the saved records of the backpack project, and a reading of how five other tools do the step from an idea to tasks (their own repositories and documents).

- **The "tests failed first" proof** (D96). The cause was confirmed from the records before anything was changed: 39 of 39 saved errors were the same refused `git worktree add`. The base checkout is now a shared clone. A test makes the project's `.git` read-only and still gets "proved".
- **`LOOK:` criteria and the lead's `look`** (D97): `speccheck.look_items`, `by_eye` and warnings in `SpecReport`; one sentence each in the tester's, reviewer's and coder's instructions; the merged group of `forge inbox`; `LEAD_SCHEMA`, `lead.md`, the decisions view, the board and the closing notice; one more thing `forge lead check` reports.
- **`forge plan apply <file>`** (`planfile.py`) and the **forge-spec** skill (D98).
- **Found and not changed:** a budget raise restarts the count of review rounds (in the roadmap).

**Checked in a real sandbox.** One Claude session on the small model, started with the settings forge gives a coder (`sandbox.claude_settings`), ran four ways of making the base checkout in a scratch project: `git worktree add` failed with the error from the records, and `git clone --shared`, the same with a separate git folder, and a plain file checkout all worked. It also showed what the sandbox refuses: creating a folder in `.git/worktrees`.

**Two review rounds by fresh contexts, a finding counted only with a failing test.** Round 1: 11 findings, all fixed (`tests/test_idea_review_*.py`). The larger ones: `--assign` reached only the tasks created in the same run; a moved plan file created every task again (a plan is now known by its `name`, and each bead carries the plan and its key, which also closed the gap of a run interrupted between creating a bead and noting it); a spec file that was not committed was named in every task although no agent's checkout would have it; a `LOOK:` criterion could still block, because only the reviewer's instructions said otherwise; the reason a proof could not be made was shown to nobody. Round 2: 7 findings, all fixed (`tests/test_idea_review2_*.py`). The important one was in a round-1 fix: the guard that keeps a finding on a `LOOK:` criterion from blocking also caught findings on criteria a test can decide ("criteria 1 and 2", a quoted sentence that resembled a marked one), which would have let real defects merge. It now errs on one side only: it applies when every criterion a finding names is marked, or its text is exactly a marked criterion. Also: a deferred or blocked task was created a second time; `--assign` assigned tasks that were no longer in the file; a misspelt `depends_on` was ignored silently.

**Not verified.** Whether the skill leads to a run without questions, and whether real reviewers name criteria in the forms the guard knows: both need a real run. A project that uses Git LFS: the proof's copy would look for large files in the wrong place (not tried; no such project yet).

